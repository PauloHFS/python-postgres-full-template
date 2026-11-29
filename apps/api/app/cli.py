"""CLI utilitário para devs.

Uso:
    python -m app.cli dump-openapi > apps/api/openapi.json
    python -m app.cli seed                       # cria admin@example.com (primeiro dev)
    python -m app.cli create-user email@x.com senha123 "Nome"
    python -m app.cli enqueue-job email.send '{"to":"a@b.com"}'
    python -m app.cli list-dead-letters [limit]
    python -m app.cli retry-dead-letter <id>
    python -m app.cli discard-dead-letter <id>
    python -m app.cli db-status
"""

from __future__ import annotations

import asyncio
import json
import secrets
import string
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from sqlalchemy import text

from app.core.logging import get_logger
from app.core.retention import run_retention_cleanup
from app.core.security import hash_password
from app.db import session as db_session
from app.jobs.app import app as procrastinate_app
from app.jobs.app import defer_job
from app.jobs.tasks.email import send_email
from app.main import app as fastapi_app
from app.services.orgs import create_personal_org, first_org_for_user
from app.services.users import erase_user_data

log = get_logger("cli")

_DEFAULT_SEED_EMAIL = "admin@example.com"
_DEFAULT_SEED_NAME = "Admin"


# -----------------------------------------------------------------------------
# Subcommands (sync e async)
# -----------------------------------------------------------------------------
def cmd_dump_openapi(_args: list[str]) -> int:
    sys.stdout.write(json.dumps(fastapi_app.openapi(), indent=2))
    return 0


def gen_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


async def _seed() -> None:
    """Cria admin se ainda não existe. Imprime credenciais na 1ª vez."""
    email = _DEFAULT_SEED_EMAIL
    async with db_session.SessionLocal() as session, session.begin():
        existing = (
            (
                await session.execute(
                    text(
                        "SELECT u.id FROM users u "
                        "JOIN user_pii p ON p.user_id = u.id "
                        "WHERE p.email = :e"
                    ),
                    {"e": email},
                )
            )
            .mappings()
            .first()
        )
        if existing:
            print(f"admin já existe (id={existing['id']}); nada a fazer.")
            return

        password = gen_password()
        row = (
            (
                await session.execute(
                    text(
                        """
                        INSERT INTO users (is_superuser, email_verified_at)
                        VALUES (TRUE, now())
                        RETURNING id, created_at
                        """
                    )
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise RuntimeError("INSERT de admin não retornou linha")
        await session.execute(
            text(
                """
                INSERT INTO user_pii (user_id, email, password_hash, full_name)
                VALUES (:uid, :e, :ph, :n)
                """
            ),
            {
                "uid": row["id"],
                "e": email,
                "ph": hash_password(password),
                "n": _DEFAULT_SEED_NAME,
            },
        )
        if await first_org_for_user(session, row["id"]) is None:
            await create_personal_org(
                session,
                user_id=row["id"],
                email=email,
                full_name=_DEFAULT_SEED_NAME,
            )
    print(f"admin criado: id={row['id']} email={email}")
    print(f"senha (guarde, não será mostrada de novo): {password}")


async def _create_user(
    email: str, password: str, full_name: str | None, *, superuser: bool = False
) -> None:
    """Cria o usuário ou garante o existente (idempotente).

    `superuser=True` promove; um usuário comum NUNCA rebaixa um admin
    (`users.is_superuser OR EXCLUDED.is_superuser`).
    """
    ph = hash_password(password)
    async with db_session.SessionLocal() as session:
        async with session.begin():
            existing = (
                (
                    await session.execute(
                        text(
                            "SELECT u.id, u.is_superuser, p.email, p.full_name "
                            "FROM users u "
                            "JOIN user_pii p ON p.user_id = u.id "
                            "WHERE p.email = :e"
                        ),
                        {"e": email},
                    )
                )
                .mappings()
                .first()
            )
            if existing is not None:
                row = (
                    (
                        await session.execute(
                            text(
                                """
                                UPDATE users
                                   SET status = 'active',
                                       is_active = TRUE,
                                       is_superuser = is_superuser OR :su,
                                       email_verified_at = COALESCE(email_verified_at, now())
                                 WHERE id = :uid
                                RETURNING id, is_superuser
                                """
                            ),
                            {"uid": existing["id"], "su": superuser},
                        )
                    )
                    .mappings()
                    .first()
                )
                pii_row = (
                    (
                        await session.execute(
                            text(
                                """
                                UPDATE user_pii
                                   SET password_hash = :ph,
                                       full_name = COALESCE(:n, full_name)
                                 WHERE user_id = :uid
                                RETURNING email, full_name
                                """
                            ),
                            {"uid": existing["id"], "ph": ph, "n": full_name},
                        )
                    )
                    .mappings()
                    .first()
                )
            else:
                row = (
                    (
                        await session.execute(
                            text(
                                """
                                INSERT INTO users (is_superuser, email_verified_at)
                                VALUES (:su, now())
                                RETURNING id, is_superuser
                                """
                            ),
                            {"su": superuser},
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    raise RuntimeError("INSERT de usuário não retornou linha")
                pii_row = (
                    (
                        await session.execute(
                            text(
                                """
                                INSERT INTO user_pii (user_id, email, password_hash, full_name)
                                VALUES (:uid, :e, :ph, :n)
                                RETURNING email, full_name
                                """
                            ),
                            {"uid": row["id"], "e": email, "ph": ph, "n": full_name},
                        )
                    )
                    .mappings()
                    .first()
                )

            if row is None or pii_row is None:
                raise RuntimeError("upsert de usuário não retornou linha")
            if await first_org_for_user(session, row["id"]) is None:
                await create_personal_org(
                    session,
                    user_id=row["id"],
                    email=str(pii_row["email"]),
                    full_name=pii_row["full_name"],
                )
        print(f"ok: id={row['id']} email={pii_row['email']} superuser={row['is_superuser']}")


async def _enqueue_job(kind: str, payload_json: str) -> None:
    """Enfileira um job via Procrastinate.

    `kind` mapeia 1:1 pro nome da task; `payload_json` são os kwargs do defer.
    """
    payload = json.loads(payload_json)
    tasks = {"email.send": send_email}
    task = tasks.get(kind)
    if task is None:
        raise SystemExit(f"kind desconhecido: {kind} (conhecidos: {sorted(tasks)})")
    # defer_async exige o App aberto (pool de conexões).
    async with procrastinate_app.open_async():
        job_id = await defer_job(task, **payload)
    print(f"queued: id={job_id} task={kind}")


async def _list_dead_letters(limit: int) -> None:
    async with db_session.SessionLocal() as session:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT id, kind, key, status, retries, created_at, error "
                        "FROM dead_letters ORDER BY created_at DESC LIMIT :limit"
                    ),
                    {"limit": limit},
                )
            )
            .mappings()
            .all()
        )
    if not rows:
        print("nenhuma dead letter")
        return
    for row in rows:
        print(
            f"#{row['id']} kind={row['kind']} key={row['key']!r} "
            f"status={row['status']} retries={row['retries']} "
            f"created_at={row['created_at']} error={row['error']}"
        )


async def _retry_dead_letter(dead_letter_id: int) -> None:
    async with db_session.SessionLocal() as session:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT id, kind, payload FROM dead_letters "
                        "WHERE id = :id AND status = 'pending'"
                    ),
                    {"id": dead_letter_id},
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise SystemExit(f"dead letter {dead_letter_id} não encontrada ou já resolvida")

        task = cast(Any, procrastinate_app).tasks.get(row["kind"])
        if task is None:
            raise SystemExit(f"task {row['kind']!r} não registrada")

        stored = cast(dict[str, Any], row["payload"]) if isinstance(row["payload"], dict) else {}
        kwargs = cast(dict[str, Any], stored.get("kwargs", stored))
        async with procrastinate_app.open_async():
            job_id = await task.defer_async(**kwargs)

        updated = (
            (
                await session.execute(
                    text(
                        "UPDATE dead_letters SET status = 'retried', "
                        "retries = retries + 1, resolved_at = now() "
                        "WHERE id = :id AND status = 'pending' RETURNING id"
                    ),
                    {"id": dead_letter_id},
                )
            )
            .mappings()
            .first()
        )
        await session.commit()

    if updated is None:
        raise SystemExit(f"dead letter {dead_letter_id} mudou de estado; não foi marcada")
    print(f"requeued: dead_letter={dead_letter_id} job_id={job_id} task={row['kind']}")


async def _discard_dead_letter(dead_letter_id: int) -> None:
    async with db_session.SessionLocal() as session:
        row = (
            (
                await session.execute(
                    text(
                        "UPDATE dead_letters SET status = 'discarded', resolved_at = now() "
                        "WHERE id = :id AND status = 'pending' RETURNING id"
                    ),
                    {"id": dead_letter_id},
                )
            )
            .mappings()
            .first()
        )
        await session.commit()
    if row is None:
        raise SystemExit(f"dead letter {dead_letter_id} não encontrada ou já resolvida")
    print(f"discarded: dead_letter={dead_letter_id}")


async def _db_status() -> None:
    async with db_session.SessionLocal() as session:
        db_ok = (await session.execute(text("SELECT 1"))).scalar_one() == 1
        row = (
            (
                await session.execute(
                    text(
                        "SELECT status::text AS status, COUNT(*) AS n "
                        "FROM procrastinate_jobs GROUP BY status"
                    )
                )
            )
            .mappings()
            .all()
        )
        jobs: dict[str, Any] = {r["status"]: r["n"] for r in row}
        sessions = (await session.execute(text("SELECT COUNT(*) FROM sessions"))).scalar_one()

    print(f"db:           {'ok' if db_ok else 'DOWN'}")
    print(f"jobs by status: {jobs or '{}'}")
    print(f"active sessions: {sessions}")


# -----------------------------------------------------------------------------
# Dispatcher
# -----------------------------------------------------------------------------
AsyncCmd = Callable[[list[str]], Coroutine[Any, Any, int]]
SyncCmd = Callable[[list[str]], int]


def _need(rank: str, n: int, args: list[str], usage_msg: str) -> int:
    if len(args) < n:
        sys.stderr.write(f"uso: {rank} {usage_msg}\n")
        return 2
    return 0


async def cmd_create_user(args: list[str]) -> int:
    if rc := _need("create-user", 2, args, "<email> <password> [name] [--superuser]"):
        return rc
    superuser = "--superuser" in args
    positional = [a for a in args if a != "--superuser"]
    await _create_user(
        positional[0],
        positional[1],
        positional[2] if len(positional) > 2 else None,
        superuser=superuser,
    )
    return 0


async def cmd_enqueue_job(args: list[str]) -> int:
    if rc := _need("enqueue-job", 1, args, "<kind> [payload-json]"):
        return rc
    await _enqueue_job(args[0], args[1] if len(args) > 1 else "{}")
    return 0


def _parse_dead_letter_id(action: str, args: list[str]) -> int | None:
    if _need(action, 1, args, "<id>"):
        return None
    try:
        return int(args[0])
    except ValueError:
        sys.stderr.write(f"uso: {action} <id> (id numérico)\n")
        return None


async def cmd_list_dead_letters(args: list[str]) -> int:
    limit = 20
    if args:
        try:
            limit = int(args[0])
        except ValueError:
            sys.stderr.write("uso: list-dead-letters [limit]\n")
            return 2
    await _list_dead_letters(limit)
    return 0


async def cmd_retry_dead_letter(args: list[str]) -> int:
    dead_letter_id = _parse_dead_letter_id("retry-dead-letter", args)
    if dead_letter_id is None:
        return 2
    await _retry_dead_letter(dead_letter_id)
    return 0


async def cmd_discard_dead_letter(args: list[str]) -> int:
    dead_letter_id = _parse_dead_letter_id("discard-dead-letter", args)
    if dead_letter_id is None:
        return 2
    await _discard_dead_letter(dead_letter_id)
    return 0


async def cmd_db_status(_args: list[str]) -> int:
    await _db_status()
    return 0


async def _list_audit_logs(limit: int) -> None:
    async with db_session.SessionLocal() as session:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT id, entity_type, entity_id, action, actor_id, org_id, "
                        "trace_id, metadata, created_at "
                        "FROM audit_logs ORDER BY id DESC LIMIT :limit"
                    ),
                    {"limit": limit},
                )
            )
            .mappings()
            .all()
        )
    if not rows:
        print("nenhum registro de auditoria")
        return
    for row in rows:
        print(
            f"#{row['id']} {row['created_at']} action={row['action']} "
            f"entity={row['entity_type']}:{row['entity_id']} "
            f"actor={row['actor_id']} org={row['org_id']} "
            f"trace_id={row['trace_id']} meta={row['metadata']}"
        )


async def export_erasure_tombstones(output_path: Path | None = None) -> list[dict[str, str]]:
    """Exporta lista de supressão (`erasure_logs`) sem PII para pós-restore."""
    async with db_session.SessionLocal() as session:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT user_id, MIN(erased_at) AS erased_at "
                        "FROM erasure_logs "
                        "GROUP BY user_id "
                        "ORDER BY MIN(erased_at) ASC"
                    )
                )
            )
            .mappings()
            .all()
        )
    tombstones = [
        {"user_id": str(r["user_id"]), "erased_at": r["erased_at"].isoformat()} for r in rows
    ]
    payload = json.dumps(tombstones, indent=2)
    if output_path is not None:
        output_path.write_text(payload + "\n", encoding="utf-8")
        print(f"exportados {len(tombstones)} tombstone(s) para {output_path}")
    else:
        sys.stdout.write(payload + "\n")
    return tombstones


async def apply_erasure_tombstones(tombstones: list[dict[str, Any]]) -> int:
    """Reaplica exclusões (Hard Delete de PII) após restauração de backup antigo."""
    applied = 0
    async with db_session.SessionLocal() as session, session.begin():
        for entry in tombstones:
            raw_uid = entry.get("user_id")
            if not isinstance(raw_uid, str) or not raw_uid:
                continue
            uid = UUID(raw_uid)
            row = (
                (
                    await session.execute(
                        text("SELECT id, status FROM users WHERE id = :uid FOR UPDATE"),
                        {"uid": uid},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                continue
            has_pii = (
                await session.execute(
                    text("SELECT 1 FROM user_pii WHERE user_id = :uid"),
                    {"uid": uid},
                )
            ).scalar_one_or_none()
            if row["status"] == "erased" and has_pii is None:
                continue
            await erase_user_data(
                session,
                user_id=uid,
                actor_id=None,
                reason="backup_restore",
            )
            applied += 1
    log.info("cli.apply_erasures", applied=applied)
    return applied


async def run_cleanup() -> dict[str, int]:
    """Executa limpeza periódica de dados expirados (mesma rotina do Procrastinate)."""
    removed = await run_retention_cleanup()
    for label, count in removed.items():
        print(f"{label}: {count} removido(s)")
    return removed


async def cmd_cleanup(_args: list[str]) -> int:
    await run_cleanup()
    return 0


async def cmd_list_audit_logs(args: list[str]) -> int:
    limit = 50
    if args:
        try:
            limit = int(args[0])
        except ValueError:
            sys.stderr.write("uso: list-audit-logs [limit]\n")
            return 2
    await _list_audit_logs(limit)
    return 0


async def cmd_export_erasure_tombstones(args: list[str]) -> int:
    out = Path(args[0]) if args else None
    await export_erasure_tombstones(out)
    return 0


async def cmd_apply_erasures(args: list[str]) -> int:
    if rc := _need("apply-erasures", 1, args, "<tombstones.json>"):
        return rc
    data = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit("arquivo de tombstones inválido: esperado JSON array")
    applied = await apply_erasure_tombstones(cast(list[dict[str, Any]], data))
    print(f"reaplicadas {applied} exclusão(ões)")
    return 0


async def cmd_seed(_args: list[str]) -> int:
    await _seed()
    return 0


# Registry: name → async handler (sync ones wrapped in trivial async).
_REGISTRY: dict[str, AsyncCmd] = {
    "dump-openapi": lambda a: _to_async(cmd_dump_openapi, a),
    "seed": cmd_seed,
    "create-user": cmd_create_user,
    "enqueue-job": cmd_enqueue_job,
    "list-dead-letters": cmd_list_dead_letters,
    "retry-dead-letter": cmd_retry_dead_letter,
    "discard-dead-letter": cmd_discard_dead_letter,
    "list-audit-logs": cmd_list_audit_logs,
    "export-erasure-tombstones": cmd_export_erasure_tombstones,
    "apply-erasures": cmd_apply_erasures,
    "db-status": cmd_db_status,
    "cleanup": cmd_cleanup,
}


async def _to_async(sync_fn: SyncCmd, args: list[str]) -> int:
    return sync_fn(args)


def usage() -> None:
    sys.stderr.write(
        "uso:\n"
        "  python -m app.cli dump-openapi\n"
        "  python -m app.cli seed\n"
        "  python -m app.cli create-user <email> <password> [name] [--superuser]\n"
        "  python -m app.cli enqueue-job <kind> [payload-json]\n"
        "  python -m app.cli list-dead-letters [limit]\n"
        "  python -m app.cli retry-dead-letter <id>\n"
        "  python -m app.cli discard-dead-letter <id>\n"
        "  python -m app.cli list-audit-logs [limit]\n"
        "  python -m app.cli export-erasure-tombstones [output-path]\n"
        "  python -m app.cli apply-erasures <tombstones-json>\n"
        "  python -m app.cli db-status\n"
        "  python -m app.cli cleanup\n"
    )


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        usage()
        return 2
    cmd, args = argv[1], argv[2:]
    handler = _REGISTRY.get(cmd)
    if handler is None:
        sys.stderr.write(f"comando desconhecido: {cmd}\n")
        usage()
        return 2
    return asyncio.run(handler(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
