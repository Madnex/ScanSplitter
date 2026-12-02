import keyring
import pytest
from keyring.backend import KeyringBackend


class MemoryKeyring(KeyringBackend):
    """In-memory vault so tests never read or write the developer's real keychain."""

    priority = 1

    def __init__(self):
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        from keyring.errors import PasswordDeleteError

        if self.store.pop((service, username), None) is None:
            raise PasswordDeleteError("not found")


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch):
    backend = MemoryKeyring()
    previous = keyring.get_keyring()
    keyring.set_keyring(backend)
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "SCANSPLITTER_HYBRID_PROVIDER",
                 "SCANSPLITTER_HYBRID_MODEL"):
        monkeypatch.delenv(name, raising=False)
    yield backend
    keyring.set_keyring(previous)
