"""Bot のエントリポイント。

systemd（EnvironmentFile=.env / ExecStart=.venv/bin/python -m bot.main）で常駐させ、
SIGTERM/SIGINT で Discord 接続を正常終了する。
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from contextlib import suppress
from pathlib import Path

import discord
from discord.ext import commands

from .config import REPO_ROOT, ConfigError, Settings
from .core.compose import compose_version
from .core.runtime import ServerManager

LOG = logging.getLogger("mcsvselector")

COG_EXTENSION = "bot.cogs.mcserver"


class MCSVSelectorBot(commands.Bot):
    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None)
        self.settings = settings
        self.server_manager = ServerManager(settings)

    async def setup_hook(self) -> None:
        await self.load_extension(COG_EXTENSION)
        if self.settings.guild_id is not None:
            guild = discord.Object(id=self.settings.guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
        else:
            synced = await self.tree.sync()
        LOG.info("スラッシュコマンドを同期しました: %d 件", len(synced))

    async def on_ready(self) -> None:
        LOG.info("Discord にログインしました: %s (id=%s)", self.user, getattr(self.user, "id", None))
        LOG.info("サーバーフォルダ: %s", self.settings.servers_dir)
        LOG.info("コマンドの登録先: %s", f"guild {self.settings.guild_id}" if self.settings.guild_id else "global")


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("discord").setLevel(logging.INFO)
    logging.getLogger("discord.http").setLevel(logging.WARNING)


def _unwritable_subdirs(root: Path) -> list[Path]:
    """SERVERS_DIR 直下のうち、Bot ユーザーが書き込めないフォルダを返す。"""
    try:
        children = sorted(path for path in root.iterdir() if path.is_dir())
    except OSError:
        return []
    return [path for path in children if not os.access(path, os.W_OK)]


async def _check_environment(settings: Settings) -> None:
    """起動時の環境チェック。致命的なものだけ例外、その他は警告ログ。"""
    LOG.info("Python: %s", sys.version.split()[0])

    servers_dir = settings.servers_dir
    try:
        servers_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        LOG.warning("SERVERS_DIR を作成できません: %s (%s)", servers_dir, exc)
    if servers_dir.is_dir():
        if not os.access(servers_dir, os.W_OK):
            LOG.warning(
                "SERVERS_DIR に書き込みできません（compose 自動生成が失敗します）: %s"
                "（所有者/権限を確認してください）",
                servers_dir,
            )
        else:
            LOG.info("サーバーフォルダ: %s", servers_dir)
            for child in _unwritable_subdirs(servers_dir):
                LOG.warning(
                    "サーバーフォルダに書き込みできません（compose 自動生成が失敗します）: %s"
                    "（所有者/権限を確認してください）",
                    child,
                )
    else:
        LOG.warning("SERVERS_DIR が存在しません: %s", servers_dir)

    ok, detail = await compose_version(settings.docker_bin)
    if ok:
        LOG.info("Docker Compose: %s", detail or "利用可能")
    else:
        LOG.warning(
            "docker compose が利用できません。起動/停止コマンドはエラーになります（Bot は継続します）: %s",
            detail,
        )
    LOG.info("リポジトリ: %s", REPO_ROOT)


async def _run() -> None:
    settings = Settings.from_env()
    _setup_logging(settings.log_level)
    await _check_environment(settings)

    bot = MCSVSelectorBot(settings)
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _request_stop(signame: str) -> None:
        LOG.info("%s を受信しました。終了します。", signame)
        stop_event.set()

    for signame in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, signame, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, _request_stop, signame)
        except (NotImplementedError, RuntimeError, ValueError):
            # Windows など add_signal_handler 非対応の環境
            try:
                signal.signal(sig, lambda *_, name=signame: _request_stop(name))
            except (OSError, ValueError):
                LOG.debug("%s のハンドラを登録できませんでした", signame)

    run_task = asyncio.create_task(bot.start(settings.token), name="discord-bot")
    stop_task = asyncio.create_task(stop_event.wait(), name="stop-waiter")
    try:
        done, _ = await asyncio.wait({run_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        if run_task in done:
            run_task.result()  # 例外（LoginFailure 等）はここで送出される
    finally:
        stop_task.cancel()
        if not bot.is_closed():
            await bot.close()
        if not run_task.done():
            run_task.cancel()
            with suppress(asyncio.CancelledError):
                await run_task


def main() -> int:
    try:
        asyncio.run(_run())
    except ConfigError as exc:
        print(f"設定エラー: {exc}", file=sys.stderr)
        return 2
    except discord.LoginFailure:
        print("Discord へのログインに失敗しました。DISCORD_TOKEN を確認してください。", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
