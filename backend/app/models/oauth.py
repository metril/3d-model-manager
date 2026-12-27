"""OAuth connections to ``/mcp``: one ``oauth_grants`` row per approved
sign-in and the hashes of the codes and tokens issued under it. Kept apart from
``api_tokens`` so that no key route can accept one by accident."""

from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class OAuthGrant(Base):
    __tablename__ = "oauth_grants"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    client_id: Mapped[str] = mapped_column(String, nullable=False)
    client_name: Mapped[str] = mapped_column(String, nullable=False)
    redirect_host: Mapped[str] = mapped_column(String, nullable=False)
    # The ``/mcp`` URL the tokens are for.
    resource: Mapped[str] = mapped_column(String, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Set when the code is exchanged; a grant never activated is swept.
    activated_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Moved on by every refresh.
    expires_at: Mapped[datetime] = mapped_column(nullable=False)

    # The names ``KeyAuth`` reads off an API key, so both pass the same checks.
    printer_ids = None

    @property
    def label(self) -> str:
        """The client's host: the part of its identity that it cannot choose."""
        return urlsplit(self.client_id).hostname or ""


class OAuthToken(Base):
    __tablename__ = "oauth_tokens"
    __table_args__ = (CheckConstraint("kind IN ('code', 'access', 'refresh')", name="kind"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    grant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("oauth_grants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String, nullable=False)
    token_hash: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # A code keeps the PKCE challenge and the redirect URI.
    payload: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
