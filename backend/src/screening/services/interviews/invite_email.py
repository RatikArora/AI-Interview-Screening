"""The invitation, written for a person to copy and paste.

This system sends no email. It composes the message and hands it to the
recruiter, who sends it from their own account — which is better than it
sounds: it arrives from a colleague rather than from a no-reply address, it
threads with whatever conversation the candidate is already having, and there
is no deliverability or domain-reputation problem to operate.

The wording is here rather than in the frontend for the same reason the consent
text is: it makes a commitment to a candidate about what is about to happen to
them, so it belongs beside the code that has to honour it. A link that says "25
minutes" while the interview is configured for 40 is a small lie we would only
notice from a complaint.

Plain text on purpose. It is going to be pasted into Gmail, and HTML pasted
into a compose window arrives as a mess.
"""

from __future__ import annotations

from dataclasses import dataclass

from screening.core.config import settings


@dataclass(frozen=True, slots=True)
class InviteEmail:
    subject: str
    body: str
    # Repeated separately so the console can offer a bare "copy link" button;
    # recruiters routinely paste the link into a thread that already exists
    # rather than sending the whole message.
    url: str


def compose(
    *,
    candidate_name: str,
    role_title: str,
    scheduled_minutes: int,
    invite_url: str,
    recruiter_name: str,
    expires_in_days: int,
) -> InviteEmail:
    """Write the invitation for one candidate.

    Says the things a candidate needs to decide whether to click: how long, what
    kind of conversation, that it is recorded, that a person decides, and that
    they can do it whenever they like. Anything they would otherwise have to ask
    the recruiter for.
    """
    first_name = candidate_name.strip().split(" ")[0] or candidate_name

    subject = f"Your {role_title} screening interview — {scheduled_minutes} minutes, whenever suits"

    body = f"""Hi {first_name},

Thanks for applying for the {role_title} role. The next step is a short
screening interview you can take whenever it suits you — no scheduling needed.

    {invite_url}

A few things so nothing is a surprise:

- It takes about {scheduled_minutes} minutes and it is a conversation, not a test.
  No coding exercise, no whiteboard, no puzzles.
- An automated interviewer asks the questions. They were written in advance
  based on your CV, so it will ask about work you have actually done.
- It is recorded — audio and video — and you are asked to agree before
  anything starts. You can decline, and that is genuinely fine.
- Nothing scores you automatically. A person on the hiring team reads the
  conversation and decides.
- If your connection drops, just open the link again and it picks up where
  you left off.

Use a quiet room, headphones if you have them, and check your microphone on
the screen before you start.

The link works for the next {expires_in_days} days. If it expires or anything
goes wrong, reply to this email and I will sort it out.

Best,
{recruiter_name}
"""

    return InviteEmail(subject=subject, body=body.strip(), url=invite_url)


def expires_in_days() -> int:
    """Whole days, rounded down — the email should never promise longer than the token lasts."""
    return max(1, settings.invite_ttl_hours // 24)


__all__ = ["InviteEmail", "compose", "expires_in_days"]
