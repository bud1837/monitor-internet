"""Ponto de entrada do Monitor de Internet."""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
from logging.handlers import RotatingFileHandler


def _setup_logging() -> None:
    from .config import data_dir, log_path

    try:
        data_dir().mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_path(), maxBytes=1_000_000, backupCount=2,
                                      encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="monitor-internet", add_help=True)
    parser.add_argument("--minimized", action="store_true",
                        help="inicia só com o ícone na bandeja")
    parser.add_argument("--theme", choices=("light", "dark"), default=None,
                        help="força o tema claro ou escuro")
    parser.add_argument("--exit-after", type=float, default=None, help=argparse.SUPPRESS)
    args, _unknown = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    _setup_logging()
    log = logging.getLogger("netmonitor")

    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    from . import APP_ID, APP_NAME
    from .config import Settings, data_dir, db_path

    if sys.platform == "win32":
        try:  # identidade própria na barra de tarefas e nas notificações
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    # Instância única: uma segunda abertura só traz a janela da primeira para a frente.
    key = f"{APP_ID}-{hashlib.md5(str(data_dir()).encode()).hexdigest()[:10]}"
    probe = QLocalSocket()
    probe.connectToServer(key)
    if probe.waitForConnected(300):
        probe.write(b"show")
        probe.waitForBytesWritten(300)
        probe.disconnectFromServer()
        return 0
    QLocalServer.removeServer(key)
    server = QLocalServer()
    server.listen(key)

    from .app import AppController
    from .db import Database
    from .ui.theme import app_icon, apply_theme

    settings = Settings.load()
    force = args.theme or (None if settings.theme == "system" else settings.theme)
    apply_theme(app, force)
    app.setWindowIcon(app_icon())
    try:
        db = Database(db_path())
    except Exception as e:
        log.exception("erro ao abrir o banco de dados")
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.critical(None, APP_NAME, f"Não foi possível abrir o banco de dados:\n{e}")
        return 1

    controller = AppController(app, settings, db)

    def on_connection() -> None:
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            conn.close()
            conn.deleteLater()
        controller.window.show_and_raise()

    server.newConnection.connect(on_connection)
    controller.start(minimized=args.minimized and settings.start_minimized)
    log.info("iniciado (minimizado=%s, bandeja=%s, janela visível=%s)", args.minimized,
             controller.tray.available, controller.window.isVisible())
    if args.exit_after:  # usado só em testes automáticos do aplicativo empacotado
        from PySide6.QtCore import QTimer

        def finish() -> None:
            snap = controller.snapshot()
            log.info("autoteste: estado=%s medições=%s latência=%s perda=%s wifi=%s bandeja visível=%s",
                     snap.state, snap.ticks, snap.avg_latency, snap.loss_pct,
                     controller.wifi_status(), controller.tray.icon.isVisible())
            controller.quit()

        QTimer.singleShot(int(args.exit_after * 1000), finish)
    code = app.exec()
    log.info("encerrado")
    return code


if __name__ == "__main__":
    sys.exit(main())
