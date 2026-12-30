"""The fallinbrain client: CLI, assistant hooks, local scrub, distillation and send queue.

Nothing here imports the server stack (FastAPI, SQLAlchemy, MCP), so the base install stays
small. ``tests/unit/test_client_imports.py`` keeps it that way.
"""
