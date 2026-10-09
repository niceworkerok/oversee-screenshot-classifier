"""Issuing and redeeming enrolment tokens.

An enrolment token is the one moment where a workstation becomes trusted, so
this is deliberately narrow. A token is single-use, short-lived, shown to an
administrator exactly once, and stored only as a digest. Every failed attempt
is recorded, because a run of failures is what a brute-force attempt looks like
(specs/spec.md FR-A1).
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import structlog
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.captures.services import discard_live_frame
from apps.devices.models import (
    ENROLLMENT_TOKEN_LIFETIME,
    SUSPICIOUS_CLOCK_OFFSET_MS,
    ConsentRecord,
    Device,
    DeviceCredential,
    DeviceStatus,
    EnrollmentToken,
    Heartbeat,
)
from apps.org.models import CapturePolicy, Organization
from apps.org.services import NoActivePolicyError, active_policy_for

logger = structlog.get_logger("oversee.devices")

# Characters a person can read aloud and type back without ambiguity: no O or
# 0, no I, L or 1. Someone reads this off a screen and types it into an
# enrolment dialog, and a misread character costs a support call.
# S105 reads these names as hardcoded passwords; they are the character set
# and separator a code is built from, not a credential.
TOKEN_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # noqa: S105
TOKEN_GROUPS = 4
TOKEN_GROUP_LENGTH = 5
# 20 characters from a 31-character alphabet is a little under 100 bits.
TOKEN_SEPARATOR = "-"  # noqa: S105


class EnrollmentError(Exception):
    """Base class, so a caller can catch every enrolment refusal at once."""


class TokenNotFoundError(EnrollmentError):
    """No token matches. Either mistyped, or never existed."""


class TokenExpiredError(EnrollmentError):
    """The token was real but has lapsed."""


class TokenAlreadyUsedError(EnrollmentError):
    """The token has already enrolled a device.

    Distinct from "not found" on purpose: an administrator needs to know
    whether a token was used, since a token used by someone else is a
    different problem from a typo.
    """


class DeviceAlreadyEnrolledError(EnrollmentError):
    """This machine is already enrolled in this organization.

    Re-enrolment is deliberately not implicit. Silently rebinding a known
    machine to whatever policy a found token carries would be a way to change
    monitoring rules without an administrator doing it.
    """


@dataclass(frozen=True)
class IssuedToken:
    """A newly created token and its one and only plaintext.

    The plaintext exists only in this object. It is never stored and cannot be
    recovered, so a caller that loses it has to issue another token.
    """

    plaintext: str
    token: EnrollmentToken


def generate_token_plaintext() -> str:
    """A grouped, unambiguous random code."""
    groups = [
        "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(TOKEN_GROUP_LENGTH))
        for _ in range(TOKEN_GROUPS)
    ]
    return TOKEN_SEPARATOR.join(groups)


def normalize_token(plaintext: str) -> str:
    """Reduce a typed code to its canonical form.

    Separators and case are cosmetic, so someone may type the code without the
    dashes or in lower case and still enrol.
    """
    return "".join(character for character in plaintext.upper() if character in TOKEN_ALPHABET)


def hash_token(plaintext: str) -> str:
    """The digest stored in place of a token.

    A plain SHA-256 with no salt, which would be wrong for a password but is
    right here: the token is nearly 100 bits of randomness, so there is no
    dictionary to attack and nothing for a salt to defend against. Unsalted
    also means the digest can be looked up directly, which is what makes
    redemption a single indexed query.
    """
    return hashlib.sha256(normalize_token(plaintext).encode("utf-8")).hexdigest()


@transaction.atomic
def issue_enrollment_token(
    organization: Organization,
    policy: CapturePolicy,
    *,
    created_by: Any | None = None,
    note: str = "",
    lifetime: timedelta = ENROLLMENT_TOKEN_LIFETIME,
) -> IssuedToken:
    """Create a token and return its plaintext for display, once."""
    plaintext = generate_token_plaintext()
    token = EnrollmentToken.objects.create(
        organization=organization,
        policy=policy,
        created_by=created_by,
        note=note,
        token_hash=hash_token(plaintext),
        expires_at=timezone.now() + lifetime,
    )

    AuditEvent.objects.record(
        "enrollment_token.issued",
        target=token,
        detail={
            "organization": organization.slug,
            "policy_version": policy.version,
            "note": note,
            "expires_at": token.expires_at.isoformat(),
        },
    )
    logger.info(
        "enrollment_token_issued",
        organization=organization.slug,
        policy_version=policy.version,
    )
    return IssuedToken(plaintext=plaintext, token=token)


def _record_failure(reason: str, **detail: Any) -> None:
    """Log a refused enrolment.

    Recorded even though no device exists yet: a sequence of these is what an
    attempt to guess a token looks like, and without them it would leave no
    trace at all.
    """
    AuditEvent.objects.record(
        "enrollment.failed",
        target_type=EnrollmentToken._meta.label,
        detail={"reason": reason, **detail},
    )
    logger.warning("enrollment_failed", reason=reason, **detail)


def consume_token(
    plaintext: str,
    *,
    hostname: str,
    machine_fingerprint: str,
    os_version: str = "",
    agent_version: str = "",
    os_username: str = "",
    os_user_sid: str = "",
    display_topology: list[dict[str, Any]] | None = None,
    device_timezone: str = "UTC",
) -> Device:
    """Redeem a token and create the device it enrols.

    The device takes the policy the token carried, not whichever version is
    active now. A token is a promise about the rules a machine will be
    monitored under, and that promise should not change between an
    administrator issuing it and someone typing it in.

    Only the device creation and the token claim are in a transaction, not the
    checks above them. Wrapping the whole function would roll back the audit
    row for a refused attempt along with everything else, and a failed
    enrolment that leaves no trace is the opposite of what the record is for.
    """
    token = (
        EnrollmentToken.objects.select_related("organization", "policy")
        .filter(token_hash=hash_token(plaintext))
        .first()
    )
    if token is None:
        _record_failure("token_not_found", fingerprint=machine_fingerprint)
        raise TokenNotFoundError("That enrolment code is not recognised.")

    if token.is_consumed:
        _record_failure("token_already_used", token_id=token.pk)
        raise TokenAlreadyUsedError("That enrolment code has already been used.")

    if token.is_expired:
        _record_failure("token_expired", token_id=token.pk)
        raise TokenExpiredError("That enrolment code has expired. Ask for a new one.")

    already_enrolled = Device.objects.filter(
        organization=token.organization, machine_fingerprint=machine_fingerprint
    ).first()
    if already_enrolled is not None:
        _record_failure(
            "device_already_enrolled",
            token_id=token.pk,
            device_id=str(already_enrolled.pk),
        )
        raise DeviceAlreadyEnrolledError(
            f"{already_enrolled.hostname} is already enrolled. Remove the existing "
            "device first if this machine is being re-enrolled."
        )

    try:
        with transaction.atomic():
            device = Device.objects.create(
                organization=token.organization,
                policy=token.policy,
                hostname=hostname,
                machine_fingerprint=machine_fingerprint,
                os_version=os_version,
                agent_version=agent_version,
                os_username=os_username,
                os_user_sid=os_user_sid,
                display_topology=display_topology or [],
                device_timezone=device_timezone,
                # Capture stays refused until the monitored person
                # acknowledges the disclosure (constitution P1).
                status=DeviceStatus.PENDING_CONSENT,
            )

            # A conditional update rather than a row lock: SQLite does not take
            # one, and this behaves the same on every backend. If another
            # request redeemed the token first, nothing is updated and the
            # device just created is rolled back with the block.
            claimed = EnrollmentToken.objects.filter(pk=token.pk, consumed_at__isnull=True).update(
                consumed_at=timezone.now(), consumed_by_device=device
            )
            if claimed == 0:
                # Raised inside the block on purpose: that is what rolls the
                # new device back. TRY301 would have it extracted, which would
                # lose the rollback.
                raise TokenAlreadyUsedError(  # noqa: TRY301
                    "That enrolment code has already been used."
                )

            AuditEvent.objects.record(
                "device.enrolled",
                target=device,
                detail={
                    "organization": token.organization.slug,
                    "hostname": hostname,
                    "policy_version": token.policy.version,
                    "agent_version": agent_version,
                    "note": token.note,
                },
            )
    except TokenAlreadyUsedError:
        # Recorded after the rollback, or the row would be discarded with it.
        _record_failure("token_already_used", token_id=token.pk)
        raise
    logger.info(
        "device_enrolled",
        device_id=str(device.pk),
        organization=token.organization.slug,
        policy_version=token.policy.version,
    )
    return device


@transaction.atomic
def revoke_device(
    device: Device,
    *,
    revoked_by: Any | None = None,
    reason: str = "",
) -> Device:
    """Withdraw a device.

    The agent stops capturing and purges its spool at the next policy poll, so
    revocation is not instantaneous — it is bounded by that interval. Existing
    captures are left alone: they are evidence covering a period when
    monitoring was authorised, and removing them is retention's job.

    Credentials are revoked at the same time, so the device cannot renew its
    access token and is locked out within the access token's lifetime rather
    than its refresh credential's.
    """
    if device.status == DeviceStatus.REVOKED:
        return device

    now = timezone.now()
    device.status = DeviceStatus.REVOKED
    device.revoked_at = now
    device.revoked_by = revoked_by
    device.save(update_fields=["status", "revoked_at", "revoked_by"])

    revoked_credentials = DeviceCredential.objects.filter(
        device=device, revoked_at__isnull=True
    ).update(revoked_at=now)

    # Retained captures stay; the preview frame goes. One is evidence covering
    # an authorised period, the other is a picture of a screen that was only
    # ever meant to be current.
    frame_discarded = discard_live_frame(device)

    AuditEvent.objects.record(
        "device.revoked",
        target=device,
        detail={
            "hostname": device.hostname,
            "organization": device.organization.slug,
            "reason": reason,
            "credentials_revoked": revoked_credentials,
            "live_frame_discarded": frame_discarded,
        },
    )
    logger.info(
        "device_revoked",
        device_id=str(device.pk),
        credentials_revoked_count=revoked_credentials,
    )
    return device


@transaction.atomic
def decommission_device(device: Device, *, reason: str = "") -> Device:
    """Record that the agent has been removed from a machine.

    Distinct from revocation: revoking is something an administrator does to a
    device, decommissioning is the device reporting that it is gone. Keeping
    them apart means the record says which happened.
    """
    if device.status == DeviceStatus.DECOMMISSIONED:
        return device

    now = timezone.now()
    device.status = DeviceStatus.DECOMMISSIONED
    device.decommissioned_at = now
    device.save(update_fields=["status", "decommissioned_at"])

    DeviceCredential.objects.filter(device=device, revoked_at__isnull=True).update(revoked_at=now)

    frame_discarded = discard_live_frame(device)

    AuditEvent.objects.record(
        "device.decommissioned",
        target=device,
        detail={
            "hostname": device.hostname,
            "reason": reason,
            "live_frame_discarded": frame_discarded,
        },
    )
    logger.info("device_decommissioned", device_id=str(device.pk))
    return device


class StaleDisclosureError(Exception):
    """The agent acknowledged wording that is not the current policy's.

    Refused rather than accepted. A consent record is the answer to "was this
    person shown what we are collecting", and accepting a digest for text
    nobody is serving any more would make that answer false.
    """


def consent_is_current(device: Device) -> bool:
    """Whether this device has acknowledged the wording currently in force.

    Keyed on the disclosure digest, not the policy version. That is the
    distinction that matters: if an administrator changes what people are told,
    the digest changes and a fresh acknowledgement is required. If they tighten
    a capture interval without changing the notice, the person has already been
    told what is being collected, and making them click again would be noise
    that teaches people to dismiss the dialog (specs/spec.md FR-C1).
    """
    return ConsentRecord.objects.filter(
        device=device,
        disclosure_sha256=device.policy.disclosure_sha256,
    ).exists()


def record_consent(
    device: Device,
    *,
    disclosure_sha256: str,
    acknowledged_at: Any,
    os_username: str = "",
    agent_version: str = "",
    source_ip: str | None = None,
) -> ConsentRecord:
    """Record that the person at this workstation accepted the notice.

    Idempotent on the device, policy and wording: an agent that retries because
    the response was lost converges on the existing row rather than creating a
    second acknowledgement of the same text.

    The stale-wording check sits outside the transaction deliberately. Wrapping
    the whole function would roll back the audit row for the refusal along with
    everything else, and a refused acknowledgement that leaves no trace is the
    opposite of what the record is for.
    """
    expected = device.policy.disclosure_sha256
    if disclosure_sha256 != expected:
        AuditEvent.objects.record(
            "device.consent_rejected",
            target=device,
            detail={
                "reason": "stale_disclosure",
                "policy_version": device.policy.version,
                "expected_sha256": expected,
                "received_sha256": disclosure_sha256,
            },
        )
        logger.warning(
            "consent_rejected_stale_disclosure",
            device_id=str(device.pk),
            policy_version=device.policy.version,
        )
        raise StaleDisclosureError(
            "That acknowledgement is for different wording than the current policy. "
            "Fetch the policy again and show the current notice."
        )

    with transaction.atomic():
        record, created = ConsentRecord.objects.get_or_create(
            device=device,
            policy=device.policy,
            disclosure_sha256=disclosure_sha256,
            defaults={
                "acknowledged_at": acknowledged_at,
                "os_username": os_username,
                "agent_version": agent_version,
                "source_ip": source_ip,
            },
        )

        if device.status == DeviceStatus.PENDING_CONSENT:
            device.status = DeviceStatus.ACTIVE
            device.save(update_fields=["status"])

        if created:
            AuditEvent.objects.record(
                "device.consent_recorded",
                target=device,
                detail={
                    "hostname": device.hostname,
                    "policy_version": device.policy.version,
                    "disclosure_sha256": disclosure_sha256,
                    "os_username": os_username,
                    "acknowledged_at": record.acknowledged_at.isoformat(),
                },
            )
            logger.info(
                "consent_recorded",
                device_id=str(device.pk),
                policy_version=device.policy.version,
            )

    return record


def policy_etag(policy: CapturePolicy) -> str:
    """A tag that changes whenever anything the agent must notice changes.

    Weak, because this is semantic equivalence rather than byte-identity: the
    same policy serialised twice is the same policy. The disclosure digest is
    included alongside the version so it is obvious from the tag itself that
    changed wording is a change the agent has to act on.
    """
    return f'W/"{policy.version}-{policy.disclosure_sha256[:16]}"'


@transaction.atomic
def sync_device_policy(device: Device) -> CapturePolicy:
    """Move a device onto its organization's active policy and record the poll.

    This is how a rule change reaches a fleet: an administrator activates a new
    version, and each agent picks it up at its next poll. Moving the device is
    what makes the consent check meaningful — if the new version changed the
    disclosure, the device is immediately no longer consented and its captures
    are refused until the person has seen the new notice.

    When an organization has no active policy the device keeps the one it has
    rather than being stopped. An agent with no rules would have to either stop
    monitoring or invent its own, and continuing under rules that were approved
    is the better of the three.
    """
    try:
        active = active_policy_for(device.organization)
    except NoActivePolicyError:
        logger.warning(
            "policy_poll_without_active_policy",
            device_id=str(device.pk),
            organization=device.organization.slug,
            serving_version=device.policy.version,
        )
        active = device.policy

    changed_fields: list[str] = []

    if device.policy_id != active.pk:
        previous_version = device.policy.version
        device.policy = active
        changed_fields.append("policy")
        AuditEvent.objects.record(
            "device.policy_changed",
            target=device,
            detail={
                "hostname": device.hostname,
                "from_version": previous_version,
                "to_version": active.version,
            },
        )

    if device.policy_version_applied != active.version:
        device.policy_version_applied = active.version
        changed_fields.append("policy_version_applied")

    if changed_fields:
        device.save(update_fields=changed_fields)

    return active


class AgentCommand:
    """What the server tells an agent to do at its next beat.

    Strings rather than an enum because the agent branches on them, so they are
    a published contract and changing one is a breaking change.

    There is deliberately no `revoked` command. A withdrawn device cannot reach
    this endpoint at all — `IsEnrolledDevice` refuses it with a 403 carrying
    `device_revoked` — so a command saying the same thing would be unreachable
    code pretending to be a safeguard.
    """

    # The active policy is newer than the one the agent applied. Fetch it.
    POLICY_CHANGED = "policy_changed"
    # The disclosure wording in force has not been acknowledged on this
    # machine. Show it and post consent; captures are being refused until then.
    CONSENT_REQUIRED = "consent_required"
    # The workstation clock is far enough out that capture timestamps cannot be
    # trusted. The agent should resynchronise.
    CLOCK_SKEWED = "clock_skewed"


def pending_commands_for(device: Device, *, clock_offset_ms: int) -> list[str]:
    """What this device needs to do, in the order it should do it.

    Consent first: a device that has not shown the current notice is having its
    captures refused, so every other instruction is secondary to fixing that.
    """
    commands: list[str] = []

    if not consent_is_current(device):
        commands.append(AgentCommand.CONSENT_REQUIRED)
    if device.is_policy_stale:
        commands.append(AgentCommand.POLICY_CHANGED)
    if abs(clock_offset_ms) > SUSPICIOUS_CLOCK_OFFSET_MS:
        commands.append(AgentCommand.CLOCK_SKEWED)

    return commands


def record_heartbeat(
    device: Device,
    *,
    reported_at: datetime,
    agent_version: str = "",
    policy_version_applied: int | None = None,
    spool_depth: int = 0,
    spool_bytes: int = 0,
    paused_until_reported: datetime | None = None,
) -> tuple[Heartbeat, list[str]]:
    """Record one beat and return it with whatever the agent must be told.

    The clock offset is measured here rather than accepted from the agent: a
    clock that is wrong cannot be trusted to report how wrong it is.

    The device row carries the latest values so a roster can be rendered
    without reading the whole heartbeat history, and the history is kept so a
    supervisor can see how a device got into the state it is in.
    """
    received_at = timezone.now()
    clock_offset_ms = round((reported_at - received_at).total_seconds() * 1000)

    heartbeat = Heartbeat.objects.create(
        device=device,
        received_at=received_at,
        reported_at=reported_at,
        clock_offset_ms=clock_offset_ms,
        agent_version=agent_version,
        policy_version_applied=policy_version_applied,
        spool_depth=spool_depth,
        spool_bytes=spool_bytes,
        paused_until_reported=paused_until_reported,
    )

    updates = {
        "last_heartbeat_at": received_at,
        "spool_depth": spool_depth,
        "clock_offset_ms": clock_offset_ms,
    }
    if agent_version:
        updates["agent_version"] = agent_version
    if policy_version_applied is not None:
        updates["policy_version_applied"] = policy_version_applied

    Device.objects.filter(pk=device.pk).update(**updates)
    # Refreshed because the commands below are decided from this row, and a
    # stale in-memory copy would report a policy as unapplied immediately after
    # the agent told us it had applied it.
    device.refresh_from_db()

    commands = pending_commands_for(device, clock_offset_ms=clock_offset_ms)

    logger.info(
        "heartbeat_recorded",
        device_id=str(device.pk),
        spool_depth=spool_depth,
        clock_offset_ms=clock_offset_ms,
        commands=commands,
    )
    return heartbeat, commands


class RefreshTokenUnknownError(Exception):
    """No credential matches that refresh token.

    A typo, a credential already cleaned up, or a guess. Distinct from reuse
    because reuse is evidence of a stolen credential and this is not.
    """


class RefreshTokenExpiredError(Exception):
    """The refresh credential is past its lifetime. The device must re-enrol."""


class RefreshTokenRevokedError(Exception):
    """The credential was revoked, which means the device was."""


class RefreshTokenReusedError(Exception):
    """A refresh credential was presented twice.

    Treated as theft, not as a mistake. A refresh token is exchanged exactly
    once and the agent stores the replacement, so a second presentation means
    either the agent lost the replacement after the server committed it, or
    somebody else has a copy. The two are indistinguishable from here, and only
    one of them is dangerous.

    So the whole device is revoked rather than this one credential. That ends an
    attacker's access immediately and costs a legitimate device a re-enrolment,
    which is a visible, recoverable inconvenience. The reverse trade — assume a
    glitch, keep issuing tokens — would hand a thief indefinite access to
    somebody's screen (specs/spec.md FR-A2).
    """


def rotate_device_credential(plaintext: str, *, source_ip: str | None = None) -> Any:
    """Exchange a refresh credential for a new pair.

    Rotation on every use, so a credential captured from disk or from the wire
    is useful only until the agent next refreshes. Reuse revokes the device.

    Deliberately not wrapped in a single transaction. The refusals below each
    write an audit row, and an atomic block would roll those back along with the
    refusal — the same mistake that cost enrolment and consent their audit
    trails earlier in this project. The successful path has its own transaction.
    """
    from apps.devices.auth import hash_credential, issue_device_tokens

    credential = (
        DeviceCredential.objects.filter(refresh_token_hash=hash_credential(plaintext))
        .select_related("device")
        .first()
    )

    if credential is None:
        logger.warning("refresh_token_unknown")
        raise RefreshTokenUnknownError(
            "That refresh token is not recognised. The device must enrol again."
        )

    device = credential.device

    if credential.was_used:
        # The dangerous case. Revoke first, then record, so an attacker racing
        # a second request loses even if the audit write is slow.
        revoke_device(device, reason="Refresh token reused; possible credential theft")
        AuditEvent.objects.record(
            "security.refresh_token_reused",
            target=device,
            detail={
                "hostname": device.hostname,
                "credential_id": credential.pk,
                "first_used_at": credential.used_at.isoformat() if credential.used_at else None,
                "source_ip": source_ip,
            },
        )
        logger.warning(
            "refresh_token_reused",
            device_id=str(device.pk),
            credential_id=credential.pk,
        )
        raise RefreshTokenReusedError(
            "That refresh token was already exchanged. The device has been revoked and "
            "must be enrolled again."
        )

    if credential.is_revoked:
        logger.info("refresh_token_revoked", device_id=str(device.pk))
        raise RefreshTokenRevokedError(
            "This device's credentials have been withdrawn. Stop capturing and remove local data."
        )

    if credential.is_expired:
        logger.info("refresh_token_expired", device_id=str(device.pk))
        raise RefreshTokenExpiredError(
            "That refresh token has expired. The device must enrol again."
        )

    if device.status in {DeviceStatus.REVOKED, DeviceStatus.DECOMMISSIONED}:
        # Belt and braces: revocation already revokes credentials, so reaching
        # here means a credential outlived its device somehow.
        logger.info("refresh_for_withdrawn_device", device_id=str(device.pk))
        raise RefreshTokenRevokedError(
            "This device has been withdrawn. Stop capturing and remove local data."
        )

    now = timezone.now()
    with transaction.atomic():
        # Claim the credential conditionally. Two refreshes racing on a flaky
        # network would otherwise both pass the check above and both mint a
        # token, leaving one of them orphaned and the next refresh looking like
        # reuse — revoking a device for the agent's retry.
        claimed = DeviceCredential.objects.filter(pk=credential.pk, used_at__isnull=True).update(
            used_at=now
        )

        if claimed == 0:
            logger.info("refresh_lost_the_race", device_id=str(device.pk))
            raise RefreshTokenReusedError(
                "That refresh token was already exchanged. Use the newer credential."
            )

        tokens = issue_device_tokens(device)
        DeviceCredential.objects.filter(pk=credential.pk).update(rotated_to=tokens.credential)

    AuditEvent.objects.record(
        "device.credential_rotated",
        target=device,
        detail={
            "hostname": device.hostname,
            "from_credential": credential.pk,
            "to_credential": tokens.credential.pk,
        },
    )
    logger.info(
        "device_credential_rotated",
        device_id=str(device.pk),
        from_credential_id=credential.pk,
        to_credential_id=tokens.credential.pk,
    )
    return tokens
