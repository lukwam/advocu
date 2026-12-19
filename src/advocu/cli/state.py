"""Shared state for advocu commands: active profile, token, community and client."""

import os
from dataclasses import dataclass
from dataclasses import field

from advocu import AdvocuClient
from advocu.cli.config import Config
from advocu.transport import API_URL_ENV
from advocu.transport import BASE_URL_ENV
from advocu.transport import DEFAULT_COMMUNITY
from advocu.transport import resolve_base_url

TOKEN_ENV = "ADVOCU_TOKEN"
COMMUNITY_ENV = "ADVOCU_COMMUNITY"
PROFILE_ENV = "ADVOCU_PROFILE"

__all__ = ["API_URL_ENV", "BASE_URL_ENV", "COMMUNITY_ENV", "PROFILE_ENV", "TOKEN_ENV", "State", "state"]


@dataclass
class State:
    """Options from the root command, shared by every subcommand."""

    profile: str | None = None
    token: str | None = None
    community: str | None = None
    config: Config = field(default_factory=Config)

    @property
    def active_profile(self) -> str:
        """The profile in use: --profile, then ADVOCU_PROFILE, then the active one."""
        return self.profile or os.environ.get(PROFILE_ENV) or self.config.active_profile

    def resolve_token(self) -> tuple[str | None, str]:
        """Return the token to use and where it came from."""
        if self.token:
            return self.token, "--token"
        if os.environ.get(TOKEN_ENV):
            return os.environ[TOKEN_ENV], TOKEN_ENV
        token = self.config.get(self.active_profile, "token")
        if token:
            return token, f"profile {self.active_profile!r}"
        return None, "none"

    def resolve_community(self) -> tuple[str, str]:
        """Return the community slug to use and where it came from."""
        if self.community:
            return self.community, "--community"
        if os.environ.get(COMMUNITY_ENV):
            return os.environ[COMMUNITY_ENV], COMMUNITY_ENV
        community = self.config.get(self.active_profile, "community")
        if community:
            return community, f"profile {self.active_profile!r}"
        return DEFAULT_COMMUNITY, "default"

    def resolve_base_url(self) -> str | None:
        """Return an explicit API base URL override from environment, if set."""
        return resolve_base_url()

    def client(self) -> AdvocuClient:
        """Return a client using the resolved token, community and base URL."""
        return AdvocuClient(
            token=self.resolve_token()[0],
            community=self.resolve_community()[0],
            base_url=self.resolve_base_url(),
        )


state = State()
