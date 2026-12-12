"""AI interview screening platform.

Layering rule (enforced by review, checked by tests/test_architecture.py):

    domain/   pure logic — imports nothing from db, llm, api, or workers
    schemas/  contracts — imports only from schemas and stdlib
    core/     config, logging, errors
    db/       persistence
    llm/      model gateway
    services/ orchestration; may use everything above
    api/      HTTP surface
    workers/  background jobs
    realtime/ the live interview agent

If `domain` ever needs to import from `db` or `llm`, the dependency is pointing
the wrong way and the interview logic has stopped being testable.
"""

__version__ = "0.1.0"
