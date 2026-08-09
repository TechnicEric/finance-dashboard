from dotenv import load_dotenv
from flask import Flask

from db import init_db
from routes.accounts import accounts_bp
from routes.backups import backups_bp
from routes.dashboard import dashboard_bp
from routes.entry import entry_bp
from routes.imports import imports_bp
from routes.transactions import transactions_bp

load_dotenv()

app = Flask(__name__)
app.register_blueprint(dashboard_bp)
app.register_blueprint(entry_bp)
app.register_blueprint(accounts_bp)
app.register_blueprint(transactions_bp)
app.register_blueprint(imports_bp)
app.register_blueprint(backups_bp)

init_db()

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
