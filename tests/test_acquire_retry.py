import pytest

from weevil.acquire import AcquisitionError, RegistryTransport, TransientAcquisitionError


def test_transient_failures_retry_with_bounded_backoff() -> None:
    delays: list[float] = []

    class FakeRegistry(RegistryTransport):
        calls = 0

        def _fetch_once(self, url: str, max_bytes: int,
                        allowed_hosts: frozenset[str]) -> bytes:
            self.calls += 1
            if self.calls < 3:
                raise TransientAcquisitionError("temporary")
            return b"done"

    transport = FakeRegistry(retries=2, pause=delays.append)
    assert transport.get("https://registry.npmjs.org/pkg", max_bytes=10,
                         allowed_hosts=frozenset({"registry.npmjs.org"})) == b"done"
    assert transport.calls == 3
    assert delays == [0.25, 0.5]


def test_permanent_failure_does_not_retry() -> None:
    class FakeRegistry(RegistryTransport):
        calls = 0

        def _fetch_once(self, url: str, max_bytes: int,
                        allowed_hosts: frozenset[str]) -> bytes:
            self.calls += 1
            raise AcquisitionError("permanent")

    transport = FakeRegistry(retries=2, pause=lambda _: None)
    with pytest.raises(AcquisitionError, match="permanent"):
        transport.get("https://registry.npmjs.org/pkg", max_bytes=10,
                      allowed_hosts=frozenset({"registry.npmjs.org"}))
    assert transport.calls == 1
