"""Content-addressed image storage.

The digest check carries the most weight: it is what makes a path traversal
impossible rather than unlikely, since an agent supplies the digest. The atomic
move matters nearly as much, because a half-written image that the database
already points at is a broken picture a reviewer meets weeks later.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from apps.common.blobstore import (
    VARIANTS,
    InvalidDigestError,
    LocalFileSystemBlobStore,
    UnknownVariantError,
    get_blob_store,
    validate_digest,
)

IMAGE = b"not really a webp, but bytes are bytes"
DIGEST = hashlib.sha256(IMAGE).hexdigest()


@pytest.fixture
def store(tmp_path: Path) -> LocalFileSystemBlobStore:
    return LocalFileSystemBlobStore(tmp_path)


class TestDigestValidation:
    def test_a_real_digest_passes(self) -> None:
        assert validate_digest(DIGEST) == DIGEST

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "short",
            "g" * 64,
            DIGEST.upper(),
            DIGEST[:63],
            DIGEST + "a",
            "../" + "a" * 61,
            "a" * 32 + "/" + "b" * 31,
        ],
    )
    def test_anything_else_is_refused(self, bad: str) -> None:
        with pytest.raises(InvalidDigestError):
            validate_digest(bad)

    @pytest.mark.parametrize("bad", [None, 42, b"a" * 64, ["a" * 64]])
    def test_non_strings_are_refused(self, bad: object) -> None:
        with pytest.raises(InvalidDigestError):
            validate_digest(bad)  # type: ignore[arg-type]

    def test_a_path_cannot_escape_the_store(self, store: LocalFileSystemBlobStore) -> None:
        """The whole point: the digest comes from an agent, so no string it
        sends may produce a path outside the root."""
        with pytest.raises(InvalidDigestError):
            store.path_for("../../../../etc/passwd")

    def test_every_built_path_stays_under_the_root(self, store: LocalFileSystemBlobStore) -> None:
        for variant in VARIANTS:
            path = store.path_for(DIGEST, variant).resolve()
            assert store.root.resolve() in path.parents


class TestVariants:
    def test_the_original_and_its_derivatives_differ(self, store: LocalFileSystemBlobStore) -> None:
        paths = {store.path_for(DIGEST, variant) for variant in VARIANTS}

        assert len(paths) == len(VARIANTS)

    def test_an_unknown_variant_is_refused(self, store: LocalFileSystemBlobStore) -> None:
        with pytest.raises(UnknownVariantError):
            store.path_for(DIGEST, "enormous")

    def test_originals_fan_out_two_levels(self, store: LocalFileSystemBlobStore) -> None:
        """A flat directory holding a month of captures is slow to list and
        unpleasant to inspect by hand."""
        path = store.path_for(DIGEST)

        assert path.parent.name == DIGEST[2:4]
        assert path.parent.parent.name == DIGEST[:2]


class TestStoringBytes:
    def test_bytes_round_trip(self, store: LocalFileSystemBlobStore) -> None:
        store.store_bytes(IMAGE, DIGEST)

        with store.open(DIGEST) as handle:
            assert handle.read() == IMAGE

    def test_storing_creates_the_directories(self, store: LocalFileSystemBlobStore) -> None:
        store.store_bytes(IMAGE, DIGEST)

        assert store.exists(DIGEST)
        assert store.size_of(DIGEST) == len(IMAGE)

    def test_storing_the_same_digest_twice_is_harmless(
        self, store: LocalFileSystemBlobStore
    ) -> None:
        """An agent that retries an upload produces the same digest, so the
        second write lands on the same path with identical bytes."""
        first = store.store_bytes(IMAGE, DIGEST)
        second = store.store_bytes(IMAGE, DIGEST)

        assert first == second
        assert store.size_of(DIGEST) == len(IMAGE)

    def test_no_scratch_file_is_left_behind(self, store: LocalFileSystemBlobStore) -> None:
        store.store_bytes(IMAGE, DIGEST)

        leftovers = list((store.root / "tmp").iterdir())
        assert leftovers == []

    def test_variants_are_stored_independently(self, store: LocalFileSystemBlobStore) -> None:
        store.store_bytes(IMAGE, DIGEST, "original")
        store.store_bytes(b"small", DIGEST, "thumb")

        assert store.size_of(DIGEST, "original") == len(IMAGE)
        assert store.size_of(DIGEST, "thumb") == len(b"small")


class TestPromotion:
    def test_a_written_file_is_moved_into_place(self, store: LocalFileSystemBlobStore) -> None:
        """Upload handling streams to a temporary file while computing the
        digest, and only then knows where the file belongs."""
        temporary = store.temporary_path(suffix=".part")
        temporary.write_bytes(IMAGE)

        store.promote(temporary, DIGEST)

        assert store.exists(DIGEST)
        assert not temporary.exists()

    def test_the_scratch_path_is_on_the_same_filesystem_as_the_blobs(
        self, store: LocalFileSystemBlobStore
    ) -> None:
        """Promotion is a rename, which is atomic within a filesystem and a
        copy across one. A half-copied image the database already points at is
        the failure this avoids."""
        temporary = store.temporary_path()

        assert store.root.resolve() in temporary.resolve().parents


class TestDeletion:
    def test_deleting_removes_the_file(self, store: LocalFileSystemBlobStore) -> None:
        store.store_bytes(IMAGE, DIGEST)

        assert store.delete(DIGEST) is True
        assert not store.exists(DIGEST)

    def test_deleting_something_absent_is_not_an_error(
        self, store: LocalFileSystemBlobStore
    ) -> None:
        """Retention runs repeatedly and must not fail on work already done."""
        assert store.delete(DIGEST) is False

    def test_every_variant_can_be_removed_at_once(self, store: LocalFileSystemBlobStore) -> None:
        store.store_bytes(IMAGE, DIGEST, "original")
        store.store_bytes(b"small", DIGEST, "thumb")

        assert store.delete_all_variants(DIGEST) == 2
        assert not any(store.exists(DIGEST, variant) for variant in VARIANTS)


class TestReconciliation:
    def test_stored_digests_can_be_listed(self, store: LocalFileSystemBlobStore) -> None:
        """A file with no database row is wasted space; a row with no file is a
        broken image a reviewer will meet."""
        store.store_bytes(IMAGE, DIGEST)
        other = hashlib.sha256(b"another").hexdigest()
        store.store_bytes(b"another", other)

        assert set(store.iter_digests()) == {DIGEST, other}

    def test_listing_an_empty_store_yields_nothing(self, store: LocalFileSystemBlobStore) -> None:
        assert list(store.iter_digests()) == []

    def test_stray_files_are_ignored(self, store: LocalFileSystemBlobStore) -> None:
        store.store_bytes(IMAGE, DIGEST)
        stray = store.root / "blobs" / "zz" / "zz" / "notadigest.webp"
        stray.parent.mkdir(parents=True, exist_ok=True)
        stray.write_bytes(b"x")

        assert set(store.iter_digests()) == {DIGEST}

    def test_scratch_files_can_be_cleared(self, store: LocalFileSystemBlobStore) -> None:
        store.temporary_path()
        store.temporary_path()

        assert store.clear_temporary() == 2
        assert list((store.root / "tmp").iterdir()) == []


class TestConfiguration:
    @pytest.mark.django_db
    def test_the_store_follows_the_media_root_setting(
        self, settings: object, tmp_path: Path
    ) -> None:
        """A function rather than a module-level instance, so pointing
        MEDIA_ROOT elsewhere in a test takes effect."""
        settings.MEDIA_ROOT = str(tmp_path / "elsewhere")  # type: ignore[attr-defined]

        assert get_blob_store().path_for(DIGEST).is_relative_to(tmp_path / "elsewhere")

    def test_the_store_is_not_inside_a_static_root(self, settings: object) -> None:
        """These bytes are served only by a view that records the access first,
        so a path the web server could reach directly would be a way around
        that (specs/constitution.md P2)."""
        media_root = Path(settings.MEDIA_ROOT).resolve()  # type: ignore[attr-defined]
        static_root = Path(settings.STATIC_ROOT).resolve()  # type: ignore[attr-defined]

        assert media_root != static_root
        assert static_root not in media_root.parents


class TestTransientFileLocks:
    """Windows holds a just-written file open for a few milliseconds while a
    scanner or the search indexer looks at it, and a rename then fails. This
    was not theoretical: it broke a real upload the first time the endpoint was
    driven against a running server.
    """

    def test_a_rename_is_retried(
        self, store: LocalFileSystemBlobStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_replace = Path.replace
        attempts = {"count": 0}

        def flaky(self: Path, target: object) -> object:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise PermissionError("being used by another process")
            return real_replace(self, target)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "replace", flaky)

        store.store_bytes(IMAGE, DIGEST)

        assert attempts["count"] == 2
        assert store.exists(DIGEST)

    def test_a_persistent_lock_eventually_raises(
        self, store: LocalFileSystemBlobStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A retry loop that never gives up would hang an upload."""

        def always_locked(self: Path, target: object) -> object:
            raise PermissionError("being used by another process")

        monkeypatch.setattr(Path, "replace", always_locked)
        monkeypatch.setattr("apps.common.blobstore.RENAME_BACKOFF_SECONDS", 0)

        with pytest.raises(PermissionError):
            store.store_bytes(IMAGE, DIGEST)

    def test_a_locked_scratch_file_does_not_fail_the_write(
        self, store: LocalFileSystemBlobStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The bytes are in place; a scratch file nobody can delete yet is for
        the reaper, not a reason to reject a capture."""
        real_unlink = Path.unlink

        def refuse_unlink(self: Path, **kwargs: object) -> None:
            if self.suffix == ".part":
                raise PermissionError("being used by another process")
            real_unlink(self, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "unlink", refuse_unlink)

        store.store_bytes(IMAGE, DIGEST)

        assert store.exists(DIGEST)
