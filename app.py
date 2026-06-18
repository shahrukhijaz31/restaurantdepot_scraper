"""
LA Food Scraper - Mobile Web Dashboard

A phone-friendly control panel for the Restaurant Depot scraper.

It does NOT reimplement the scraper. It runs your existing scripts
(restaurant_depot_scraper.py and sync_products_page.py) as background
processes, streams their output to the browser, and shows the scraped
products straight from the same MySQL database.

Open it on your phone, tap "Add to Home Screen", and it behaves like an app.

Run:
    pip install -r requirements.txt
    python app.py
Then visit http://localhost:8000 (or your machine's LAN IP) from your phone.
"""

import os
import sys
import threading
import subprocess
from collections import deque

import pymysql
from dotenv import load_dotenv
from flask import Flask, jsonify, request, render_template

load_dotenv()

# ===========================
# Configuration
# ===========================

MYSQL_HOST = os.getenv('MYSQL_HOST', 'localhost')
MYSQL_USER = os.getenv('MYSQL_USER')
MYSQL_PASSWORD = os.getenv('MYSQL_PASSWORD')
MYSQL_DATABASE = os.getenv('MYSQL_DATABASE')
MYSQL_PORT = int(os.getenv('MYSQL_PORT', '3306'))
MYSQL_SSL = os.getenv('MYSQL_SSL', '').lower() in ('1', 'true', 'yes')

# Optional shared password so a public URL isn't wide open. Leave unset to disable.
DASHBOARD_PASSWORD = os.getenv('DASHBOARD_PASSWORD')

PORT = int(os.getenv('DASHBOARD_PORT', '8000'))

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))

# The two stages the dashboard can launch. Keyed by the id used in the URL.
JOBS = {
    'collect': {
        'label': 'Collect product URLs',
        'script': 'restaurant_depot_scraper.py',
    },
    'sync': {
        'label': 'Scrape product details',
        'script': 'sync_products_page.py',
    },
}

# ===========================
# Background job runner
# ===========================


class JobRunner:
    """Runs one scraper script at a time and keeps a rolling log buffer."""

    def __init__(self):
        self._lock = threading.Lock()
        self._process = None
        self._current = None          # job id currently running
        self._log = deque(maxlen=2000)
        self._finished_code = None    # exit code of the last finished job

    def is_running(self):
        return self._process is not None and self._process.poll() is None

    def start(self, job_id):
        with self._lock:
            if self.is_running():
                return False, f"A job is already running: {JOBS[self._current]['label']}"

            script = JOBS[job_id]['script']
            self._log.clear()
            self._finished_code = None
            self._current = job_id
            self._append(f"$ python {script}")

            # Unbuffered so output streams line-by-line instead of in chunks.
            self._process = subprocess.Popen(
                [sys.executable, '-u', script],
                cwd=PROJECT_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            threading.Thread(target=self._pump, args=(self._process,), daemon=True).start()
            return True, f"Started: {JOBS[job_id]['label']}"

    def stop(self):
        with self._lock:
            if self.is_running():
                self._process.terminate()
                self._append("[stopped by user]")
                return True
            return False

    def _pump(self, proc):
        for line in iter(proc.stdout.readline, ''):
            self._append(line.rstrip('\n'))
        code = proc.wait()
        self._finished_code = code
        self._append(f"[finished with exit code {code}]")

    def _append(self, line):
        self._log.append(line)

    def status(self):
        return {
            'running': self.is_running(),
            'current': self._current,
            'label': JOBS[self._current]['label'] if self._current else None,
            'finished_code': self._finished_code,
            'log': list(self._log),
        }


runner = JobRunner()

# ===========================
# Flask app
# ===========================

app = Flask(__name__)


def _auth_ok():
    if not DASHBOARD_PASSWORD:
        return True
    supplied = request.headers.get('X-Dashboard-Password') or request.args.get('pw')
    return supplied == DASHBOARD_PASSWORD


@app.before_request
def _guard():
    # Allow the page + login check through; protect the action/data endpoints.
    if request.path.startswith('/api/') and not _auth_ok():
        return jsonify({'error': 'unauthorized'}), 401


def get_db():
    kwargs = dict(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DATABASE,
        port=MYSQL_PORT,
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=10,
    )
    if MYSQL_SSL:
        # DigitalOcean managed MySQL requires SSL (ssl-mode=REQUIRED).
        kwargs['ssl'] = {'ssl': {}}
    return pymysql.connect(**kwargs)


@app.route('/')
def index():
    return render_template('index.html',
                           needs_password=bool(DASHBOARD_PASSWORD),
                           jobs=JOBS)


@app.route('/api/run/<job_id>', methods=['POST'])
def run_job(job_id):
    if job_id not in JOBS:
        return jsonify({'error': 'unknown job'}), 404
    ok, message = runner.start(job_id)
    return jsonify({'ok': ok, 'message': message}), (200 if ok else 409)


@app.route('/api/stop', methods=['POST'])
def stop_job():
    stopped = runner.stop()
    return jsonify({'ok': stopped})


@app.route('/api/status')
def status():
    return jsonify(runner.status())


@app.route('/api/products')
def products():
    page = max(int(request.args.get('page', 1)), 1)
    per_page = min(max(int(request.args.get('per_page', 25)), 1), 100)
    search = (request.args.get('q') or '').strip()
    offset = (page - 1) * per_page

    where = ''
    params = []
    if search:
        where = ("WHERE product_name LIKE %s OR brand_name LIKE %s "
                 "OR product_code LIKE %s OR upc_code LIKE %s")
        like = f"%{search}%"
        params = [like, like, like, like]

    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM products {where}", params)
            total = cur.fetchone()['n']
            cur.execute(
                f"""SELECT id, product_name, brand_name, product_code, upc_code,
                           unit_price, case_price, discounted_unit_price,
                           discounted_case_price, availability, sale_flag,
                           img_url, url
                    FROM products {where}
                    ORDER BY id DESC
                    LIMIT %s OFFSET %s""",
                params + [per_page, offset],
            )
            rows = cur.fetchall()
        conn.close()
    except Exception as e:
        return jsonify({'error': f'Database error: {e}'}), 500

    return jsonify({
        'total': total,
        'page': page,
        'per_page': per_page,
        'pages': (total + per_page - 1) // per_page,
        'rows': rows,
    })


@app.route('/api/stats')
def stats():
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM products")
            products_count = cur.fetchone()['n']
            cur.execute("SELECT COUNT(*) AS n FROM categories")
            categories_count = cur.fetchone()['n']
        conn.close()
    except Exception as e:
        return jsonify({'error': f'Database error: {e}'}), 500
    return jsonify({'products': products_count, 'categories': categories_count})


if __name__ == '__main__':
    print(f"\n  LA Food Scraper dashboard running on http://0.0.0.0:{PORT}")
    print(f"  On this PC:    http://localhost:{PORT}")
    print(f"  On your phone: http://<this-PC-LAN-IP>:{PORT}  (same Wi-Fi)\n")
    app.run(host='0.0.0.0', port=PORT, threaded=True)
