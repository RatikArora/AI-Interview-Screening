"""The upload cap has to refuse a large file without first holding it.

``await file.read()`` buffers the whole body and only then lets documents.py
measure it, so the 10 MB guard could only fire once the bytes were already
resident. On a 1 GB container that makes the limit the thing that reports the
outage rather than the thing that prevents it.
"""

from __future__ import annotations

import io

import pytest
from fastapi import UploadFile

from screening.api.routers.recruiter import _read_capped
from screening.core.errors import ValidationError
from screening.services.documents import MAX_FILE_BYTES


def _upload(data: bytes) -> UploadFile:
    return UploadFile(filename="resume.pdf", file=io.BytesIO(data))


async def test_a_normal_resume_is_read_whole() -> None:
    body = b"%PDF-1.4\n" + b"x" * 5000
    assert await _read_capped(_upload(body)) == body


async def test_a_file_over_the_limit_is_refused() -> None:
    with pytest.raises(ValidationError):
        await _read_capped(_upload(b"x" * (MAX_FILE_BYTES + 1)))


async def test_a_file_exactly_on_the_limit_is_allowed() -> None:
    """Off-by-one guard: the limit is the largest acceptable size, not the
    smallest rejected one.
    """
    assert len(await _read_capped(_upload(b"x" * MAX_FILE_BYTES))) == MAX_FILE_BYTES


async def test_an_oversized_file_is_not_buffered_whole_before_refusing() -> None:
    """The point of the change. Reading stops shortly after the cap is passed,
    so a 200 MB upload costs one chunk over the limit, not 200 MB of resident
    memory.
    """
    consumed = 0

    class Counting(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            nonlocal consumed
            chunk = super().read(size)
            consumed += len(chunk)
            return chunk

    huge = UploadFile(filename="huge.pdf", file=Counting(b"x" * (MAX_FILE_BYTES * 20)))
    with pytest.raises(ValidationError):
        await _read_capped(huge)

    # One chunk of slack over the cap, nowhere near the 200 MB offered.
    assert consumed < MAX_FILE_BYTES * 2
