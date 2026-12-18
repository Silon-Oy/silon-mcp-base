"""The access decision: who may sign in and keep using their tokens.

This is the single place that decides. Every sign-in calls ``AccessPolicy.is_allowed`` with
the claims of a verified Google ID token, and every later use of an issued token calls
``AccessPolicy.still_allowed`` with the stored address, so removing an address or a domain
from the lists takes effect at once.

A user is let in by either list:

- ``emails``: the verified address is on the list. Any Google account qualifies, Workspace
  or not.
- ``domains``: the signed ``hd`` (Workspace domain) claim is on the list and the address
  belongs to that same domain. A plain Google account whose address merely ends in an
  allowed domain does not qualify, because only the Workspace administrator controls ``hd``.

The ``hd`` value of the request URL is never an input: Google's account chooser can be
bypassed, so only the signed claim counts.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any


def _domain(email: str) -> str:
    return email.lower().rsplit("@", 1)[1]


@dataclass(frozen=True)
class AccessPolicy:
    emails: frozenset[str] = frozenset()
    domains: frozenset[str] = frozenset()

    @classmethod
    def of(cls, emails: Collection[str] = (), domains: Collection[str] = ()) -> AccessPolicy:
        return cls(
            frozenset(email.strip().lower() for email in emails),
            frozenset(domain.strip().lower() for domain in domains),
        )

    @property
    def domain_hint(self) -> str | None:
        """The domain to preselect in Google's account chooser, when it is the only way in.

        Only a UI hint: the decision is ``is_allowed`` on the signed claims.
        """
        if len(self.domains) == 1 and not self.emails:
            return next(iter(self.domains))
        return None

    def is_allowed(self, claims: Mapping[str, Any]) -> bool:
        """Return True when a verified Google identity may sign in."""
        if claims.get("email_verified") is not True:
            return False
        email = claims.get("email")
        if not isinstance(email, str) or "@" not in email:
            return False
        address = email.strip().lower()
        if address in self.emails:
            return True
        hd = claims.get("hd")
        if not isinstance(hd, str):
            return False
        return _domain(address) == hd.lower() and hd.lower() in self.domains

    def still_allowed(self, email: str) -> bool:
        """Return True when a stored address is still on either list.

        Sign-in already required a domain-based address to match the signed ``hd`` claim,
        so the stored address carries the Workspace domain it was let in by.
        """
        if "@" not in email:
            return False
        address = email.strip().lower()
        return address in self.emails or _domain(address) in self.domains
