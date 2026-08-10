from pathlib import Path

from dotenv import load_dotenv
from flask import Flask

import db
from routes.accounts import accounts_bp
from routes.backups import backups_bp
from routes.dashboard import dashboard_bp
from routes.entry import entry_bp
from routes.imports import imports_bp
from routes.transactions import transactions_bp

load_dotenv()


def create_app(db_path=None):
    """Build and configure the Flask app.

    Args:
        db_path: Optional override for the SQLite database file (e.g. a
            pytest tmp_path). When None, uses FINANCE_DB_PATH / the default
            data/finances.db exactly as before.

    Returns:
        A configured Flask app with all blueprints registered and the
        database initialized (tables created/migrated).
    """
    if db_path is not None:
        db.DB_PATH = Path(db_path)

    application = Flask(__name__)
    application.register_blueprint(dashboard_bp)
    application.register_blueprint(entry_bp)
    application.register_blueprint(accounts_bp)
    application.register_blueprint(transactions_bp)
    application.register_blueprint(imports_bp)
    application.register_blueprint(backups_bp)

    db.init_db()
    return application


app = create_app()

if __name__ == "__main__":
    import socket

    hostname = socket.gethostname()
    try:
        local_ip = socket.gethostbyname(hostname)
    except Exception:
        local_ip = "127.0.0.1"
    print("\n  Local:   http://localhost:5001")
    print(f"  Network: http://{local_ip}:5001  (iPhone on same WiFi)\n")
    app.run(host="0.0.0.0", port=5001, debug=False)
