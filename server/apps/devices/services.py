"""Devices: joining, checking in, and being withdrawn.

Enrolment used to be the one moment where a workstation became trusted, and
most of this module was built around proving a machine was allowed to join —
first a single-use code, then an organisation-wide key. Both are gone, and as
of 2026-10-11 any machine that can reach this server can enrol into it
(`specs/plan.md` §2.6). Refusals are still recorded, because a run of them is
now the only sign left that something is trying.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import structlog
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.context import current_audit_context
from apps.audit.models import AuditEvent
from apps.devices.models import (
    SUSPICIOUS_CLOCK_OFFSET_MS,
    Device,
    DeviceCredential,
    DeviceStatus,
    Heartbeat,
)
from apps.org.models import CapturePolicy, Organization
from apps.org.services import NoActivePolicyError, active_policy_for

logger = structlog.get_logger("oversee.devices")


class EnrollmentError(Exception):
    """Base class for a refused enrolment."""


class EnrollmentUnavailableError(EnrollmentError):
    """This server cannot say which organization a machine would join.

    Not a refusal of the machine — enrolment is open — but of the server's
    own state: no organization has been set up, or there is more than one and
    nothing left to decide between them with.
    """


def _record_failure(reason: str, **detail: Any) -> None:
    """Log a refused enrolment.

    Recorded even though no device exists to attach it to. With open
    enrolment there is no key left to guess, so what this catches is a
    misconfigured server rather than an attacker — but it is also the only
    trace an enrolment attempt leaves when it does not succeed.
    """
    AuditEvent.objects.record("enrollment.failed", detail={"reason": reason, **detail})
    logger.warning("enrollment_failed", reason=reason, **detail)


def _organization_to_join() -> Organization | None:
    """Which organization an enrolling machine belongs to.

    Enrolment carries no credential any more, so nothing in the request can
    decide this. With one organization there is nothing to decide. With
    several — which happens the moment anybody runs a second `setup`, or
    leaves a test organization behind — guessing would silently file
    somebody's screenshots under an organization their supervisor cannot see,
    so the answer comes from `OVERSEE_ENROLMENT_ORG` instead.

    Refusing on ambiguity was the first attempt and it was wrong: it bricked
    enrolment on a real database that had picked up a stray organization, with
    an error the person at the machine could do nothing about.
    """
    named = Organization.objects.filter(slug=settings.OVERSEE_ENROLMENT_ORG).first()
    if named is not None:
        return named

    only = Organization.objects.order_by("pk")[:2]
    return only[0] if len(only) == 1 else None


def enrol_device(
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
    """Enrol a workstation.

    Open enrolment, as of 2026-10-11: any machine that can reach this server
    can join it. Single-use codes went first, then the shared key, each time
    because the owner wanted installing the agent to be copying a folder and
    running it — and each time what was given up was part of the answer to
    "is this machine allowed here". There is now no answer to that at all.

    That is a deliberate trade for loopback or a trusted LAN of ten known
    workstations, and it is the control to put back before this server is
    reachable from anywhere else: a stranger who can route to it can enrol and
    start filling the review pages with a screen nobody asked for.
    `specs/plan.md` §2.6 records it.

    A machine that is already enrolled is re-enrolled rather than refused. Its
    row, its history and its policy stay; it is issued a fresh token. The
    alternative made the common case — an agent reinstalled, or its local
    credentials cleared — need an administrator to delete the device first,
    for no gain: the machine is the same machine, and its fingerprint says so.
    """
    organization = _organization_to_join()
    if organization is None:
        _record_failure("enrollment_unavailable", fingerprint=machine_fingerprint)
        raise EnrollmentUnavailableError(
            "This server has no organization to enrol into. Run manage.py setup, or set "
            "OVERSEE_ENROLMENT_ORG to the slug of an organization that exists."
        )

    policy = active_policy_for(organization)

    existing = Device.objects.filter(
        organization=organization, machine_fingerprint=machine_fingerprint
    ).first()

    with transaction.atomic():
        if existing is not None:
            device = existing
            device.hostname = hostname
            device.os_version = os_version
            device.agent_version = agent_version
            device.os_username = os_username
            device.os_user_sid = os_user_sid
            # registered_username is left alone on re-enrol: it is a supervisor
            # label now, not something the agent sends, so overwriting it here
            # would wipe a supervisor's name every time a machine reinstalls.
            device.display_topology = display_topology or []
            device.device_timezone = device_timezone
            device.status = DeviceStatus.ACTIVE
            device.save()
        else:
            device = Device.objects.create(
                organization=organization,
                policy=policy,
                hostname=hostname,
                machine_fingerprint=machine_fingerprint,
                os_version=os_version,
                agent_version=agent_version,
                os_username=os_username,
                os_user_sid=os_user_sid,
                display_topology=display_topology or [],
                device_timezone=device_timezone,
                # Active immediately. Capture used to stay refused until the
                # monitored person acknowledged the notice; the notice was
                # removed on 2026-10-11 (`specs/plan.md` §2.7).
                status=DeviceStatus.ACTIVE,
            )

        AuditEvent.objects.record(
            "device.enrolled",
            target=device,
            detail={
                "organization": organization.slug,
                "hostname": hostname,
                "policy_version": device.policy.version,
                "agent_version": agent_version,
                "re_enrolled": existing is not None,
            },
        )

    logger.info(
        "device_enrolled",
        device_id=str(device.pk),
        organization=organization.slug,
        re_enrolled=existing is not None,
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

    Its credential is revoked at the same time, so the next request it makes
    is refused with `device_revoked` — which is how an agent that missed the
    policy poll finds out.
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

    AuditEvent.objects.record(
        "device.revoked",
        target=device,
        detail={
            "hostname": device.hostname,
            "organization": device.organization.slug,
            "reason": reason,
            "credentials_revoked": revoked_credentials,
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

    AuditEvent.objects.record(
        "device.decommissioned",
        target=device,
        detail={
            "hostname": device.hostname,
            "reason": reason,
        },
    )
    logger.info("device_decommissioned", device_id=str(device.pk))
    return device


def policy_etag(policy: CapturePolicy, device: Device) -> str:
    """A tag that changes whenever anything the agent must notice changes.

    Weak, because this is semantic equivalence rather than byte-identity: the
    same policy serialised twice is the same policy. The disclosure digest is
    included alongside the version so it is obvious from the tag itself that
    changed wording is a change the agent has to act on. The device's capture
    interval is in here too, because it is sent to the agent and is now per
    device, so a change to it must invalidate this device's cached policy
    without touching anyone else's.
    """
    return f'W/"{policy.version}-{policy.disclosure_sha256[:16]}-{device.capture_interval_seconds}"'


def note_device_ip(device: Device) -> None:
    """Record the address this device last connected from, if it changed.

    Called on the agent's enrol, heartbeat and upload, so a supervisor always
    has a current address to recognise the machine by now that the agent asks
    for no name (FR-A4, FR-R1). The address is the one the audit middleware
    already worked out for this request, so there is one answer rather than two
    that could disagree. Written only when it changes: a device checks in often,
    and storing the same address each time would be a write per poll for
    nothing.
    """
    ip = current_audit_context().source_ip
    if ip and device.last_seen_ip != ip:
        device.last_seen_ip = ip
        device.save(update_fields=["last_seen_ip"])


@transaction.atomic
def sync_device_policy(device: Device) -> CapturePolicy:
    """Move a device onto its organization's active policy and record the poll.

    This is how a rule change reaches a fleet: an administrator activates a new
    version, and each agent picks it up at its next poll.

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
    # The workstation clock is far enough out that capture timestamps cannot be
    # trusted. The agent should resynchronise.
    CLOCK_SKEWED = "clock_skewed"


def pending_commands_for(device: Device, *, clock_offset_ms: int) -> list[str]:
    """What this device needs to do, in the order it should do it."""
    commands: list[str] = []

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
