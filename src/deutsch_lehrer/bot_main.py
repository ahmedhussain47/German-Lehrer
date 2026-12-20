"""Command line for the Telegram tutor: run, migrate, import, check-models, refill, status."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from deutsch_lehrer.logsafe import configure_logging
from deutsch_lehrer.settings import SettingsError, load_settings

logger = logging.getLogger("deutsch_lehrer")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="deutsch-lehrer-bot", description=__doc__)
    parser.add_argument("--env-file", default=".env", help="path to the .env file")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="start the bot (long polling)")
    run.add_argument("--dev", action="store_true", help="use TELEGRAM_DEV_BOT_TOKEN")
    run.add_argument("--no-setup-test", action="store_true",
                     help="do not send the first test notification")
    sub.add_parser("migrate", help="back up and migrate the database")
    imp = sub.add_parser("import-gva", help="import German-Vocab-App vocabulary.db")
    imp.add_argument("path", type=Path)
    words = sub.add_parser("import-words", help="import a JSON word list as already-seen words")
    words.add_argument("path", type=Path)
    sub.add_parser("check-models", help="send one tiny prompt per model (uses budget)")
    refill = sub.add_parser("refill", help="generate vocabulary into the reserve")
    refill.add_argument("--batches", type=int, default=1)
    sub.add_parser("status", help="reserve, deliveries and LLM budget")
    sub.add_parser("backup", help="online backup of the database")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    command = args.command or "run"
    try:
        settings = load_settings(args.env_file)
    except SettingsError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    configure_logging(settings.secrets())
    try:
        if command == "run":
            _run(settings, dev=args.dev, setup_test=not args.no_setup_test)
        else:
            asyncio.run(_admin(settings, command, args))
    except SettingsError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


def _run(settings, *, dev: bool, setup_test: bool) -> None:
    from deutsch_lehrer.runtime import build_runtime
    from deutsch_lehrer.single_instance import AlreadyRunningError, InstanceLock
    from deutsch_lehrer.tg.app import build_application

    settings.check_telegram(dev=dev)
    token = settings.bot_token(dev=dev)
    lock = InstanceLock(settings.database_path.parent, token)
    try:
        lock.acquire()
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(3) from None
    try:
        rt = build_runtime(settings)
        app = build_application(rt, token, send_setup_test=setup_test)
        logger.info("Starting long polling (%s bot); models: %s", "dev" if dev else "main",
                    ", ".join(settings.model_chain))
        app.run_polling(drop_pending_updates=False, allowed_updates=["message", "callback_query"])
    finally:
        lock.release()


async def _admin(settings, command: str, args: argparse.Namespace) -> None:
    from deutsch_lehrer.runtime import build_runtime

    if command == "backup":
        from deutsch_lehrer.storage.db import Database

        db = Database(settings.database_path, settings.backup_dir)
        print(db.backup("manual"))
        db.close()
        return
    rt = build_runtime(settings)
    try:
        if command == "migrate":
            print(f"Tutor schema version: {rt.db.schema_version()}")
        elif command == "import-words":
            from deutsch_lehrer.vocab.importer import import_word_list

            rt.db.backup("pre_word_list_import")
            wl = import_word_list(rt.repo, args.path)
            print(json.dumps({"added": wl.added, "already_known": wl.existing,
                              "starred": wl.saved, "invalid": wl.invalid},
                             ensure_ascii=False, indent=2))
        elif command == "import-gva":
            from deutsch_lehrer.vocab.importer import import_german_vocab_app

            rt.db.backup("pre_gva_import")
            report = import_german_vocab_app(rt.repo, args.path)
            print(json.dumps({
                "imported": report.imported,
                "delivered_imported": report.delivered_imported,
                "queue_imported": report.queued_imported,
                "skipped": report.skipped,
                "already_imported": report.already_imported,
                "marked_delivered_since_last_import": report.newly_delivered,
                "duplicates": report.duplicates,
                "invalid": report.invalid,
            }, ensure_ascii=False, indent=2))
        elif command == "check-models":
            from deutsch_lehrer.llm.openrouter import probe_models

            for model, ok, detail in await probe_models(rt.llm):
                status = "SKIP" if detail == "skipped" else "OK  " if ok else "FAIL"
                print(f"{status} {model}" + ("" if detail == "skipped" else f": {detail}"))
        elif command == "refill":
            settings_ = rt.repo.settings()
            for _ in range(max(1, args.batches)):
                outcome = await rt.generator.generate_batch(settings_)
                print(f"{outcome.model} · {outcome.topic}: +{len(outcome.added)} "
                      f"(rejected {len(outcome.rejected)}: {outcome.rejected})")
            print(f"Reserve now {rt.repo.reserve_count()}")
        elif command == "status":
            print(json.dumps({
                "tutor_schema": rt.db.schema_version(),
                "reserve": rt.repo.reserve_count(),
                "delivered_words": len(rt.repo.delivered_vocab(100000)),
                "deliveries": rt.repo.delivery_counts(),
                "settings": rt.repo.settings().model_dump(),
                "llm_budget": rt.budget.summary(),
            }, ensure_ascii=False, indent=2, default=str))
    finally:
        await rt.aclose()


if __name__ == "__main__":
    main()
