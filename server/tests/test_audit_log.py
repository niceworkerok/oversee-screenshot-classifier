"""The audit log: writing rows, and refusing to change them.

The immutability tests carry the weight. An accountability record that the
people it describes can edit is worth nothing, so every route to changing a row
is tried here: the instance, the queryset, bulk update, bulk delete, and
cascade from a deleted account (specs/constitution.md P2).
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import User

from apps.accounts.models import Role
from apps.accounts.services import create_profile
from apps.audit.context import (
    bind_audit_context,
    clear_audit_context,
    current_audit_context,
)
from apps.audit.models import (
    SYSTEM_ACTOR_LABEL,
    AuditEvent,
    AuditLogImmutableError,
    describe_actor,
)
from apps.org.models import Organization

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_context() -> None:
    """Context variables outlive a test, so clear them between tests."""
    clear_audit_context()


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def supervisor(organization: Organization) -> object:
    account = User.objects.create_user(username="dana", password="unused")
    return create_profile(account, organization, Role.SUPERVISOR)


class TestRecording:
    def test_a_row_is_written(self) -> None:
        event = AuditEvent.objects.record("policy.activated")

        assert event.pk is not None
        assert event.action == "policy.activated"

    def test_without_an_actor_the_row_belongs_to_the_system(self) -> None:
        """A management command or migration is a legitimate actor, not a
        missing value."""
        event = AuditEvent.objects.record("retention.purge")

        assert event.actor is None
        assert event.actor_label == SYSTEM_ACTOR_LABEL

    def test_an_explicit_actor_is_used(self, supervisor: object) -> None:
        event = AuditEvent.objects.record("screenshot.viewed", actor=supervisor)  # type: ignore[arg-type]

        assert event.actor == supervisor
        assert "dana" in event.actor_label

    def test_the_bound_actor_is_used_when_none_is_given(self, supervisor: object) -> None:
        bind_audit_context(actor=supervisor, source_ip="10.0.0.5", request_id="req-1234")  # type: ignore[arg-type]

        event = AuditEvent.objects.record("policy.updated")

        assert event.actor == supervisor
        assert event.source_ip == "10.0.0.5"
        assert event.request_id == "req-1234"

    def test_an_explicit_actor_beats_the_bound_one(
        self, organization: Organization, supervisor: object
    ) -> None:
        """A command acting on someone's behalf names them explicitly."""
        other = create_profile(
            User.objects.create_user(username="admin2", password="unused"),
            organization,
            Role.ADMIN,
        )
        bind_audit_context(actor=supervisor)  # type: ignore[arg-type]

        event = AuditEvent.objects.record("policy.created", actor=other)

        assert event.actor == other

    def test_a_target_object_fills_in_type_and_id(self, organization: Organization) -> None:
        event = AuditEvent.objects.record("organization.renamed", target=organization)

        assert event.target_type == "org.Organization"
        assert event.target_id == str(organization.pk)

    def test_explicit_target_strings_are_kept(self) -> None:
        """A target that no longer exists can still be named."""
        event = AuditEvent.objects.record(
            "device.revoked", target_type="devices.Device", target_id="gone-forever"
        )

        assert event.target_id == "gone-forever"

    def test_detail_defaults_to_an_empty_object(self) -> None:
        assert AuditEvent.objects.record("policy.activated").detail == {}

    def test_detail_is_stored(self) -> None:
        event = AuditEvent.objects.record(
            "policy.updated", detail={"from_version": 1, "to_version": 2}
        )

        event.refresh_from_db()
        assert event.detail == {"from_version": 1, "to_version": 2}

    def test_str_names_the_action_actor_and_target(
        self, organization: Organization, supervisor: object
    ) -> None:
        event = AuditEvent.objects.record(
            "organization.renamed",
            target=organization,
            actor=supervisor,  # type: ignore[arg-type]
        )

        assert "organization.renamed" in str(event)
        assert "dana" in str(event)


class TestImmutability:
    def test_an_existing_row_cannot_be_saved_again(self) -> None:
        event = AuditEvent.objects.record("policy.activated")
        event.action = "policy.deactivated"

        with pytest.raises(AuditLogImmutableError):
            event.save()

    def test_an_instance_cannot_be_deleted(self) -> None:
        event = AuditEvent.objects.record("policy.activated")

        with pytest.raises(AuditLogImmutableError):
            event.delete()

    def test_a_queryset_cannot_be_updated(self) -> None:
        AuditEvent.objects.record("policy.activated")

        with pytest.raises(AuditLogImmutableError):
            AuditEvent.objects.all().update(action="nothing.happened")

    def test_a_queryset_cannot_be_deleted(self) -> None:
        AuditEvent.objects.record("policy.activated")

        with pytest.raises(AuditLogImmutableError):
            AuditEvent.objects.all().delete()

    def test_a_filtered_queryset_cannot_be_deleted(self) -> None:
        AuditEvent.objects.record("policy.activated")

        with pytest.raises(AuditLogImmutableError):
            AuditEvent.objects.filter(action="policy.activated").delete()

    def test_the_row_survives_every_attempt(self) -> None:
        event = AuditEvent.objects.record("policy.activated")

        for attempt in (
            lambda: event.delete(),
            lambda: AuditEvent.objects.all().delete(),
            lambda: AuditEvent.objects.all().update(action="x"),
        ):
            with pytest.raises(AuditLogImmutableError):
                attempt()

        event.refresh_from_db()
        assert event.action == "policy.activated"


class TestActorDeletion:
    def test_deleting_an_account_keeps_the_row(self, supervisor: object) -> None:
        """The person goes; the record of what they did stays."""
        event = AuditEvent.objects.record("screenshot.viewed", actor=supervisor)  # type: ignore[arg-type]

        supervisor.user.delete()  # type: ignore[attr-defined]

        event.refresh_from_db()
        assert event.pk is not None

    def test_the_actor_name_survives_the_account(self, supervisor: object) -> None:
        """Otherwise the row would say someone viewed this screenshot without
        saying who, which is not an audit trail."""
        event = AuditEvent.objects.record("screenshot.viewed", actor=supervisor)  # type: ignore[arg-type]

        supervisor.user.delete()  # type: ignore[attr-defined]

        event.refresh_from_db()
        assert event.actor is None
        assert "dana" in event.actor_label


class TestAuditContext:
    def test_an_unbound_context_is_empty(self) -> None:
        context = current_audit_context()

        assert context.actor is None
        assert context.source_ip is None
        assert context.request_id == ""

    def test_clearing_removes_a_bound_actor(self, supervisor: object) -> None:
        """Worker threads are reused, so a leftover actor would be recorded as
        having made somebody else's change."""
        bind_audit_context(actor=supervisor, source_ip="10.0.0.5")  # type: ignore[arg-type]

        clear_audit_context()

        assert current_audit_context().actor is None
        assert AuditEvent.objects.record("policy.updated").actor is None


class TestActorDescription:
    def test_system_actor(self) -> None:
        assert describe_actor(None) == SYSTEM_ACTOR_LABEL

    def test_a_person_is_named_with_their_role(self, supervisor: object) -> None:
        assert describe_actor(supervisor) == "dana (supervisor)"  # type: ignore[arg-type]


class TestOrdering:
    def test_newest_first(self) -> None:
        first = AuditEvent.objects.record("policy.created")
        second = AuditEvent.objects.record("policy.activated")

        assert list(AuditEvent.objects.all()[:2]) == [second, first]
