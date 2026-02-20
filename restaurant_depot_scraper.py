"""
Restaurant Depot URL Collector - Threaded Playwright Version

This script logs into Restaurant Depot and collects product URLs from various categories.
It uses multiple browser threads for parallel scraping with anti-detection stealth settings.
All product URLs are stored in a MySQL database.

For scraping detailed product information, use sync_products_page.py after running this script.

Requirements:
    - Playwright
    - MySQL database
    - Python packages: playwright, pymysql, python-dotenv
"""

import json
import logging
import os
import ssl
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from threading import Lock
from time import sleep

import pymysql
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

# Load environment variables from .env file
load_dotenv()

# ===========================
# Logging Configuration
# ===========================

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(threadName)s] %(levelname)s: %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('scraper.log', mode='a', encoding='utf-8'),
    ]
)
logger = logging.getLogger('rd_scraper')

# ===========================
# Configuration
# ===========================

# Login credentials from environment variables
LOGIN_EMAIL = os.getenv('RD_EMAIL')
LOGIN_PASSWORD = os.getenv('RD_PASSWORD')

# MySQL configuration from environment variables
MYSQL_HOST = os.getenv('MYSQL_HOST', 'localhost')
MYSQL_USER = os.getenv('MYSQL_USER')
MYSQL_PASSWORD = os.getenv('MYSQL_PASSWORD')
MYSQL_DATABASE = os.getenv('MYSQL_DATABASE')
MYSQL_PORT = int(os.getenv('MYSQL_PORT', '3306'))
MYSQL_SSL = os.getenv('MYSQL_SSL', 'false').lower() == 'true'

# Threading configuration
MAX_WORKERS = 3  # Number of concurrent browser threads

# Base URL
BASE_URL = "https://member.restaurantdepot.com"

# Anti-detection browser arguments
STEALTH_ARGS = [
    '--no-sandbox',
    '--disable-blink-features=AutomationControlled',
    '--disable-features=IsolateOrigins,site-per-process',
    '--disable-infobars',
    '--disable-dev-shm-usage',
    '--disable-setuid-sandbox',
    '--no-first-run',
    '--no-default-browser-check',
    '--window-size=1920,1080',
]

STEALTH_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/120.0.0.0 Safari/537.36'
)

# Ordered list of selectors to try, from most specific to most general
PRODUCT_SELECTORS = [
    'div[aria-label$="product card"] a[href*="/products/"]',
    'a[href*="/store/jetro-restaurant-depot/products/"]',
    'div[role="group"][aria-label*="product card"] a',
    'a[href*="/products/"]',
]

# Category URL Mapping
CATEGORY_URL_MAP = {
    "/store/jetro-restaurant-depot/collections/n-soft-drinks-34220": "Soft Drinks",
    "/store/jetro-restaurant-depot/collections/n-sports-drinks-2483": "Sports Drinks",
    "/store/jetro-restaurant-depot/collections/n-coffee-65890": "Coffee",
    "/store/jetro-restaurant-depot/collections/n-water-sparkling-water-75265": "Water & Sparkling Water",
    "/store/jetro-restaurant-depot/collections/n-energy-drinks-53326": "Energy Drinks",
    "/store/jetro-restaurant-depot/collections/n-juice-70697": "Juice",
    "/store/jetro-restaurant-depot/collections/n-milk-88610": "Milk (Beverages)",
    "/store/jetro-restaurant-depot/collections/n-mixers-non-alcoholic-drinks-50769": "Mixers & Non-Alcoholic Drinks",
    "/store/jetro-restaurant-depot/collections/n-tea-23516": "Tea",
    "/store/jetro-restaurant-depot/collections/n-drink-mixes-56668": "Drink Mixes",
    "/store/jetro-restaurant-depot/collections/n-crackers-68019": "Crackers",
    "/store/jetro-restaurant-depot/collections/n-pudding-gelatin-95393": "Pudding & Gelatin",
    "/store/jetro-restaurant-depot/collections/n-cookies-sweet-treats-23040": "Cookies & Sweet Treats",
    "/store/jetro-restaurant-depot/collections/n-chocolate-candy-75864": "Chocolate & Candy",
    "/store/jetro-restaurant-depot/collections/n-nuts-trail-mix-1652": "Nuts & Trail Mix",
    "/store/jetro-restaurant-depot/collections/n-dried-fruit-fruit-snacks-59736": "Dried Fruit & Fruit Snacks",
    "/store/jetro-restaurant-depot/collections/n-chips-84745": "Chips",
    "/store/jetro-restaurant-depot/collections/n-dips-48565": "Dips",
    "/store/jetro-restaurant-depot/collections/n-more-snacks-18223": "More Snacks",
    "/store/jetro-restaurant-depot/collections/n-fruit-cups-applesauce-1152": "Fruit Cups & Applesauce",
    "/store/jetro-restaurant-depot/collections/n-popcorn-pretzels-76579": "Popcorn & Pretzels",
    "/store/jetro-restaurant-depot/collections/n-gum-mints-67920": "Gum & Mints",
    "/store/jetro-restaurant-depot/collections/rc-perishables": "Perishables",
    "/store/jetro-restaurant-depot/collections/n-milk-cream-39826": "Milk & Cream",
    "/store/jetro-restaurant-depot/collections/n-yogurt-88556": "Yogurt",
    "/store/jetro-restaurant-depot/collections/n-cheese-473": "Cheese",
    "/store/jetro-restaurant-depot/collections/n-eggs-23005": "Eggs",
    "/store/jetro-restaurant-depot/collections/n-butter-33226": "Butter",
    "/store/jetro-restaurant-depot/collections/rc-deli-beef": "Deli Beef",
    "/store/jetro-restaurant-depot/collections/rc-deli-ham": "Deli Ham",
    "/store/jetro-restaurant-depot/collections/rc-deli-chicken": "Deli Chicken",
    "/store/jetro-restaurant-depot/collections/rc-other-deli-meats": "Other Deli Meats",
    "/store/jetro-restaurant-depot/collections/rc-dry-groceries": "Dry Groceries (Main)",
    "/store/jetro-restaurant-depot/collections/n-pasta-grains-dried-goods-75634": "Pasta, Grains, & Dried Goods",
    "/store/jetro-restaurant-depot/collections/n-baking-cooking-20184": "Baking & Cooking",
    "/store/jetro-restaurant-depot/collections/n-canned-goods-soups-70578": "Canned Goods & Soups",
    "/store/jetro-restaurant-depot/collections/n-sauces-condiments-48162": "Sauces & Condiments",
    "/store/jetro-restaurant-depot/collections/n-nut-butters-spreads-63843": "Nut Butters & Spreads",
    "/store/jetro-restaurant-depot/collections/rc-smallwares": "Smallwares",
    "/store/jetro-restaurant-depot/collections/rc-sir-lawrence": "Sir Lawrence",
    "/store/jetro-restaurant-depot/collections/rc-commercial-cooking-equipment": "Commercial Cooking Equipment",
    "/store/jetro-restaurant-depot/collections/rc-clothing-apparel": "Clothing & Apparel",
    "/store/jetro-restaurant-depot/collections/n-chicken-4162": "Chicken",
    "/store/jetro-restaurant-depot/collections/n-beef-37022": "Beef",
    "/store/jetro-restaurant-depot/collections/n-pork-99187": "Pork",
    "/store/jetro-restaurant-depot/collections/n-turkey-83100": "Turkey",
    "/store/jetro-restaurant-depot/collections/n-hot-dogs-sausages-86387": "Hot Dogs & Sausages",
    "/store/jetro-restaurant-depot/collections/n-lamb-80604": "Lamb",
    "/store/jetro-restaurant-depot/collections/n-specialty-meats-21251": "Specialty Meats",
    "/store/jetro-restaurant-depot/collections/n-plant-based-meat-32040": "Plant-Based Meat",
    "/store/jetro-restaurant-depot/collections/n-deli-meats-37573": "Deli Meats (Fresh/Frozen)",
    "/store/jetro-restaurant-depot/collections/n-frozen-meats-43319": "Frozen Meats",
    "/store/jetro-restaurant-depot/collections/rc-fresh-seafood": "Fresh Seafood",
    "/store/jetro-restaurant-depot/collections/rc-frozen-seafood": "Frozen Seafood",
    "/store/jetro-restaurant-depot/collections/n-fresh-fruits-3590": "Fresh Fruits",
    "/store/jetro-restaurant-depot/collections/n-fresh-vegetables-38110": "Fresh Vegetables",
    "/store/jetro-restaurant-depot/collections/n-herbs-39976": "Herbs",
    "/store/jetro-restaurant-depot/collections/rc-frozen-foods": "Frozen Foods (Main)",
    "/store/jetro-restaurant-depot/collections/n-frozen-breads-doughs-90378": "Frozen Breads & Doughs",
    "/store/jetro-restaurant-depot/collections/rc-frozen-fruits": "Frozen Fruits",
    "/store/jetro-restaurant-depot/collections/n-frozen-vegetables-39040": "Frozen Vegetables",
    "/store/jetro-restaurant-depot/collections/n-frozen-desserts-52243": "Ice Cream & Frozen Desserts",
    "/store/jetro-restaurant-depot/collections/n-frozen-appetizers-and-sides-44862": "Frozen Appetizers and Sides",
    "/store/jetro-restaurant-depot/collections/rc-ice": "Ice",
    "/store/jetro-restaurant-depot/collections/n-cleaning-solutions-60665": "Cleaning Solutions",
    "/store/jetro-restaurant-depot/collections/n-laundry-90915": "Laundry",
    "/store/jetro-restaurant-depot/collections/n-trash-bins-bags-64005": "Trash Bins & Bags",
    "/store/jetro-restaurant-depot/collections/n-candles-air-fresheners-83426": "Candles & Air Fresheners",
    "/store/jetro-restaurant-depot/collections/n-cleaning-tools-36366": "Cleaning Tools",
    "/store/jetro-restaurant-depot/collections/n-housewares-75967": "Housewares",
    "/store/jetro-restaurant-depot/collections/n-pest-control-91748": "Pest Control",
    "/store/jetro-restaurant-depot/collections/n-paper-goods-97220": "Paper Goods",
    "/store/jetro-restaurant-depot/collections/n-disposables-14791": "Disposables",
    "/store/jetro-restaurant-depot/collections/rc-retail-groceries-food": "Retail Groceries (Food)",
    "/store/jetro-restaurant-depot/collections/n-retail-groceries-non-food-70588": "Retail Groceries (Non-Food)",
}


# ===========================
# Helper Functions
# ===========================

def create_stealth_context(browser):
    """Create a browser context with anti-detection measures."""
    context = browser.new_context(
        viewport={'width': 1920, 'height': 1080},
        user_agent=STEALTH_USER_AGENT,
        locale='en-US',
        timezone_id='America/Los_Angeles',
        java_script_enabled=True,
    )
    context.add_init_script("""
        // Remove webdriver flag
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        // Override plugins to look real
        Object.defineProperty(navigator, 'plugins', {
            get: () => [1, 2, 3, 4, 5]
        });
        // Override languages
        Object.defineProperty(navigator, 'languages', {
            get: () => ['en-US', 'en']
        });
        // Override platform
        Object.defineProperty(navigator, 'platform', {
            get: () => 'Win32'
        });
        // Remove chrome automation indicators
        window.chrome = { runtime: {} };
    """)
    return context


def create_db_connection():
    """Create a new MySQL database connection (thread-safe — one per thread)."""
    try:
        connect_kwargs = {
            'host': MYSQL_HOST,
            'user': MYSQL_USER,
            'password': MYSQL_PASSWORD,
            'database': MYSQL_DATABASE,
            'port': MYSQL_PORT,
            'charset': 'utf8mb4',
            'cursorclass': pymysql.cursors.DictCursor,
        }
        if MYSQL_SSL:
            ssl_context = ssl.create_default_context()
            connect_kwargs['ssl'] = ssl_context

        conn = pymysql.connect(**connect_kwargs)
        cursor = conn.cursor()
        logger.info("MySQL connection established.")
        return conn, cursor
    except pymysql.MySQLError as e:
        logger.error(f"Error connecting to MySQL: {e}")
        return None, None


def perform_login(page, label=""):
    """Perform login on a given page instance."""
    logger.info(f"Performing login{f' ({label})' if label else ''}...")
    try:
        page.goto(
            'https://member.restaurantdepot.com/rest/sso/auth/restaurantdepot/init?'
            'return_to=https%3A%2F%2Fwww.restaurantdepot.com%2F',
            timeout=60000
        )

        # Wait for the email field to be ready
        page.locator('input#email').wait_for(state='visible', timeout=60000)
        logger.info("  Login page loaded, filling credentials...")

        page.locator('input#email').fill(LOGIN_EMAIL)
        sleep(1)
        page.locator('input#password').fill(LOGIN_PASSWORD)
        sleep(2)
        page.locator('button[type="submit"]').click()

        # Wait for OAuth redirect to complete
        page.wait_for_url(
            lambda url: "restaurantdepot.com" in url and "login.restaurantdepot.com" not in url,
            timeout=60000
        )
        sleep(3)

        logger.info(f"  Login successful. Current URL: {page.url}")

        # Dismiss any post-login popups
        dismiss_popup(page)
        return True
    except Exception as e:
        logger.error(f"  Login failed: {e}")
        return False


def check_session_expired(page):
    """Check if the session has expired on a given page."""
    try:
        current_url = page.url
        if "login.restaurantdepot.com" in current_url:
            return True

        oauth_indicators = ["oauth2", "/authorize", "sso/auth", "b2c_1a_verifymember"]
        if any(indicator in current_url.lower() for indicator in oauth_indicators):
            return True

        page_content = page.content()
        sign_in_texts = ["sign in with your email", "sign in to your account", "enter your email"]
        if any(text in page_content.lower() for text in sign_in_texts):
            return True

        return False
    except Exception:
        return False


def dismiss_popup(page):
    """Dismiss any promotional popups that appear after login."""
    try:
        get_started = page.locator('button:has-text("Get Started")').first
        if get_started.is_visible(timeout=3000):
            logger.info("  Dismissing 'Get Started' popup...")
            get_started.click(timeout=3000)
            sleep(2)
            return
    except Exception:
        pass

    try:
        close_btn = page.locator('button[aria-label*="close"], button[aria-label*="Close"]').first
        if close_btn.is_visible(timeout=2000):
            logger.info("  Dismissing popup via close button...")
            close_btn.click(timeout=3000)
            sleep(2)
            return
    except Exception:
        pass


def click_confirm_if_present(page):
    """Try to find and click a 'Confirm' button on the page."""
    try:
        xpath_button = page.locator('xpath=//button/span[text()="Confirm"]/..').first
        if xpath_button.is_visible(timeout=1500):
            xpath_button.click(timeout=3000)
            logger.info("  Confirm button clicked (XPath).")
            sleep(2)
            return
    except (PlaywrightTimeoutError, Exception):
        pass

    try:
        text_button = page.locator('button:has-text("Confirm")').first
        if text_button.is_visible(timeout=1500):
            text_button.click(timeout=3000)
            logger.info("  Confirm button clicked (Text).")
            sleep(2)
            return
    except (PlaywrightTimeoutError, Exception):
        pass


def scroll_to_load_products(page, max_scrolls=60):
    """
    Scroll down to load all products using network idle detection.
    Stops after 2 consecutive scrolls with no new content.
    """
    # Wait for initial products to render before scrolling
    for selector in PRODUCT_SELECTORS:
        try:
            page.locator(selector).first.wait_for(state='attached', timeout=10000)
            logger.info(f"  Products detected on page, starting scroll...")
            break
        except Exception:
            continue

    last_height = page.evaluate("document.body.scrollHeight")
    last_product_count = 0
    no_change_count = 0
    scroll_count = 0
    load_more_clicks = 0

    while scroll_count < max_scrolls:
        # Scroll to bottom
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")

        # Wait for network to settle instead of fixed sleep
        try:
            page.wait_for_load_state('networkidle', timeout=5000)
        except Exception:
            sleep(2)

        # Small pause for JS rendering
        sleep(1.0)

        # Check for "Load More" button
        try:
            load_more = page.locator('button:has-text("Load More")').first
            if load_more.is_visible(timeout=1500):
                logger.info(f"  'Load More' button - clicking #{load_more_clicks + 1}")
                load_more.click()
                load_more_clicks += 1
                try:
                    page.wait_for_load_state('networkidle', timeout=8000)
                except Exception:
                    sleep(3)
                no_change_count = 0
                continue
        except Exception:
            pass

        new_height = page.evaluate("document.body.scrollHeight")

        # Count current products as another signal
        current_product_count = 0
        for selector in PRODUCT_SELECTORS:
            try:
                count = page.locator(selector).count()
                if count > current_product_count:
                    current_product_count = count
            except Exception:
                pass

        if new_height == last_height and current_product_count == last_product_count:
            no_change_count += 1
            if no_change_count >= 2:
                logger.info(
                    f"  Scroll complete: {scroll_count} scrolls, "
                    f"{load_more_clicks} Load More clicks, "
                    f"{current_product_count} products detected"
                )
                break
        else:
            no_change_count = 0

        last_height = new_height
        last_product_count = current_product_count
        scroll_count += 1

    return True


def get_product_hrefs(page, category_name=""):
    """
    Extract product URLs using multiple fallback selectors.
    Returns deduplicated list of hrefs.
    """
    for i, selector in enumerate(PRODUCT_SELECTORS):
        try:
            elements = page.locator(selector).all()
            if elements:
                hrefs = []
                for el in elements:
                    try:
                        href = el.get_attribute("href")
                        if href and "/products/" in href:
                            # Normalize: remove query params and fragments
                            href = href.split("?")[0].split("#")[0]
                            hrefs.append(href)
                    except Exception:
                        continue

                unique_hrefs = list(dict.fromkeys(hrefs))  # Dedupe preserving order
                if unique_hrefs:
                    logger.info(
                        f"  Selector #{i+1} matched: {len(unique_hrefs)} "
                        f"unique product URLs using '{selector}'"
                    )
                    return unique_hrefs
        except Exception as e:
            logger.debug(f"  Selector #{i+1} failed: {e}")
            continue

    logger.warning(f"  No products found with any selector for '{category_name}'")
    return []


def capture_debug_info(page, category_name, label="debug"):
    """Capture screenshot and HTML for debugging when scraping fails."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = category_name.replace(" ", "_").replace("/", "_").replace("&", "and")[:30]
    os.makedirs("debug_screenshots", exist_ok=True)

    screenshot_path = f"debug_screenshots/{safe_name}_{label}_{timestamp}.png"
    try:
        page.screenshot(path=screenshot_path, full_page=True)
        logger.info(f"  Debug screenshot saved: {screenshot_path}")
    except Exception as e:
        logger.warning(f"  Failed to save screenshot: {e}")

    html_path = f"debug_screenshots/{safe_name}_{label}_{timestamp}.html"
    try:
        html_content = page.content()
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        logger.info(f"  Debug HTML saved: {html_path}")
    except Exception as e:
        logger.warning(f"  Failed to save HTML: {e}")

    try:
        logger.info(f"  Current URL: {page.url}")
        logger.info(f"  Page title: {page.title()}")
    except Exception:
        pass


def save_product_urls_to_file(shared_results, results_lock):
    """Save current product URLs to JSON file (thread-safe)."""
    with results_lock:
        product_list = list(shared_results['product_list'])
        url_to_category = dict(shared_results['url_to_category'])

    unique_urls = list(dict.fromkeys(product_list))
    product_data = {
        "total_products": len(unique_urls),
        "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "products": [
            {"url": url, "category": url_to_category.get(url, "Unknown")}
            for url in unique_urls
        ]
    }
    try:
        with open("product_urls.json", "w", encoding="utf-8") as f:
            json.dump(product_data, f, ensure_ascii=False, indent=2)
        logger.info(f"Saved {len(unique_urls)} product URLs to product_urls.json")
    except Exception as e:
        logger.error(f"Error saving product URLs: {e}")


def add_urls_to_database(cursor, conn, urls, category_name):
    """Add product URLs to database. Uses INSERT IGNORE for efficiency."""
    if not conn or not cursor:
        return 0, 0

    added_count = 0
    skipped_count = 0

    for url in urls:
        try:
            # Ensure URL is complete
            if url.startswith('/'):
                full_url = BASE_URL + url
            elif not url.startswith('http'):
                full_url = BASE_URL + '/' + url
            else:
                full_url = url

            # Check if URL already exists
            cursor.execute("SELECT id FROM products WHERE url = %s", (full_url,))
            existing = cursor.fetchone()

            if not existing:
                cursor.execute(
                    "INSERT INTO products (url, category) VALUES (%s, %s)",
                    (full_url, category_name)
                )
                added_count += 1
            else:
                skipped_count += 1

        except Exception as e:
            logger.error(f"  Error adding URL to database: {e}")
            continue

    try:
        conn.commit()
        logger.info(f"  DB: Added {added_count} new, skipped {skipped_count} existing")
    except Exception as e:
        logger.error(f"  DB: Error committing: {e}")
        conn.rollback()

    return added_count, skipped_count


# ===========================
# Worker Function (runs in each thread)
# ===========================

def worker_scrape_categories(worker_id, categories, results_lock, shared_results, failed_categories):
    """
    Worker function for threaded scraping. Each worker has its own
    Playwright instance, browser, context, page, and DB connection.
    """
    logger.info(f"Worker-{worker_id} starting with {len(categories)} categories")

    pw = None
    browser = None
    context = None
    page = None
    conn = None
    cursor = None

    try:
        # Initialize own Playwright + browser with stealth
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True, args=STEALTH_ARGS)
        context = create_stealth_context(browser)
        page = context.new_page()

        # Initialize own DB connection
        conn, cursor = create_db_connection()

        # Login
        if not perform_login(page, label=f"Worker-{worker_id}"):
            logger.error(f"Worker-{worker_id}: Login failed, aborting worker")
            return

        # Process each category
        for idx, (url_path, category_name) in enumerate(categories, 1):
            category_url = BASE_URL + url_path
            logger.info(f"Worker-{worker_id} [{idx}/{len(categories)}] Processing: {category_name}")

            try:
                # Navigate to category
                try:
                    page.goto(category_url, timeout=60000)
                    sleep(3)
                except Exception as e:
                    logger.warning(f"  Navigation failed: {e}, re-logging in...")
                    if not perform_login(page, label=f"Worker-{worker_id}-retry"):
                        logger.error(f"  Re-login failed, skipping {category_name}")
                        with results_lock:
                            failed_categories.append((url_path, category_name))
                        continue
                    page.goto(category_url, timeout=60000)
                    sleep(3)

                # Check session
                if check_session_expired(page):
                    logger.warning("  Session expired, re-logging in...")
                    if not perform_login(page, label=f"Worker-{worker_id}-session"):
                        logger.error(f"  Re-login failed, skipping {category_name}")
                        with results_lock:
                            failed_categories.append((url_path, category_name))
                        continue
                    page.goto(category_url, timeout=60000)
                    sleep(3)

                click_confirm_if_present(page)

                # Scroll to load all products
                scroll_to_load_products(page)

                # Extract product URLs
                product_hrefs = get_product_hrefs(page, category_name)

                if not product_hrefs:
                    logger.warning(f"  0 products found for '{category_name}' - capturing debug info")
                    capture_debug_info(page, category_name, f"w{worker_id}_zero")
                    with results_lock:
                        failed_categories.append((url_path, category_name))
                    continue

                # Add to database (thread-local connection, no lock needed)
                if cursor and conn:
                    add_urls_to_database(cursor, conn, product_hrefs, category_name)

                # Add to shared results (needs lock)
                with results_lock:
                    shared_results['product_list'].extend(product_hrefs)
                    for href in product_hrefs:
                        shared_results['url_to_category'][href] = category_name

                logger.info(f"  Found {len(product_hrefs)} URLs for '{category_name}'")

                # Save to JSON after each category
                save_product_urls_to_file(shared_results, results_lock)

            except Exception as e:
                logger.error(f"  Error processing '{category_name}': {e}")
                capture_debug_info(page, category_name, f"w{worker_id}_error")
                with results_lock:
                    failed_categories.append((url_path, category_name))

            # Small delay between categories to avoid rate limiting
            sleep(2)

    except Exception as e:
        logger.error(f"Worker-{worker_id} fatal error: {e}")
    finally:
        if cursor:
            try:
                cursor.close()
            except Exception:
                pass
        if conn:
            try:
                conn.close()
            except Exception:
                pass
        if context:
            try:
                context.close()
            except Exception:
                pass
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if pw:
            try:
                pw.stop()
            except Exception:
                pass
        logger.info(f"Worker-{worker_id} cleanup complete.")


# ===========================
# Main Scraper Class
# ===========================

class RestaurantDepotScraper:
    """
    Main scraper class for Restaurant Depot products using Playwright.
    Coordinates threaded workers for parallel URL collection.
    """

    def __init__(self):
        """Initialize the scraper."""
        self.product_list = []
        self.url_to_category = {}
        self.failed_categories = []

    def retry_failed_categories(self, shared_results, results_lock):
        """
        Retry categories that got 0 results in threaded mode.
        Uses a single headed browser with longer timeouts.
        """
        if not self.failed_categories:
            return

        logger.info(f"\n{'='*70}")
        logger.info(f"Retrying {len(self.failed_categories)} failed categories with HEADED browser")
        logger.info(f"{'='*70}")

        pw = None
        browser = None
        context = None
        page = None
        conn = None
        cursor = None

        try:
            pw = sync_playwright().start()
            browser = pw.chromium.launch(headless=False, args=STEALTH_ARGS)
            context = create_stealth_context(browser)
            page = context.new_page()

            conn, cursor = create_db_connection()

            if not perform_login(page, label="headed-retry"):
                logger.error("Headed browser login failed, cannot retry")
                return

            still_failed = []

            for idx, (url_path, category_name) in enumerate(self.failed_categories, 1):
                category_url = BASE_URL + url_path
                logger.info(f"Retry [{idx}/{len(self.failed_categories)}] {category_name}")

                try:
                    page.goto(category_url, timeout=60000, wait_until="load")
                    sleep(5)

                    if check_session_expired(page):
                        perform_login(page, label="headed-retry-session")
                        page.goto(category_url, timeout=60000, wait_until="load")
                        sleep(5)

                    click_confirm_if_present(page)
                    scroll_to_load_products(page, max_scrolls=80)

                    product_hrefs = get_product_hrefs(page, category_name)

                    if product_hrefs:
                        if cursor and conn:
                            add_urls_to_database(cursor, conn, product_hrefs, category_name)

                        self.product_list.extend(product_hrefs)
                        for href in product_hrefs:
                            self.url_to_category[href] = category_name

                        # Update shared results and save to JSON
                        with results_lock:
                            shared_results['product_list'].extend(product_hrefs)
                            for href in product_hrefs:
                                shared_results['url_to_category'][href] = category_name
                        save_product_urls_to_file(shared_results, results_lock)

                        logger.info(f"  Retry SUCCESS: {len(product_hrefs)} URLs for '{category_name}'")
                    else:
                        logger.warning(f"  Retry FAILED: still 0 products for '{category_name}'")
                        capture_debug_info(page, category_name, "retry_zero")
                        still_failed.append((url_path, category_name))

                except Exception as e:
                    logger.error(f"  Retry error for '{category_name}': {e}")
                    still_failed.append((url_path, category_name))

            if still_failed:
                logger.warning(f"\n{len(still_failed)} categories still failed after retry:")
                for _, name in still_failed:
                    logger.warning(f"  - {name}")

        except Exception as e:
            logger.error(f"Headed retry fatal error: {e}")
        finally:
            if cursor:
                try:
                    cursor.close()
                except Exception:
                    pass
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
            if context:
                try:
                    context.close()
                except Exception:
                    pass
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass
            if pw:
                try:
                    pw.stop()
                except Exception:
                    pass

    def run(self):
        """Main execution method - collects product URLs using threaded workers."""
        try:
            logger.info("=" * 70)
            logger.info("Restaurant Depot URL Collector - Starting (Threaded)")
            logger.info("=" * 70)
            logger.info(f"Categories to process: {len(CATEGORY_URL_MAP)}")
            logger.info(f"Worker threads: {MAX_WORKERS}")
            logger.info("NOTE: This script only collects product URLs.")
            logger.info("To scrape product details, run: python sync_products_page.py")
            logger.info("=" * 70)

            # Validate environment
            if not LOGIN_EMAIL or not LOGIN_PASSWORD:
                logger.error("RD_EMAIL and RD_PASSWORD must be set in .env file")
                return

            # Truncate products table for a fresh run
            conn, cursor = create_db_connection()
            if conn and cursor:
                try:
                    cursor.execute("TRUNCATE TABLE products")
                    conn.commit()
                    logger.info("Truncated products table for fresh collection.")
                except Exception as e:
                    logger.error(f"Failed to truncate products table: {e}")
                finally:
                    cursor.close()
                    conn.close()

            # Partition categories into chunks for each worker
            all_categories = list(CATEGORY_URL_MAP.items())
            chunk_size = len(all_categories) // MAX_WORKERS + 1
            chunks = [
                all_categories[i:i + chunk_size]
                for i in range(0, len(all_categories), chunk_size)
            ]

            results_lock = Lock()
            shared_results = {
                'product_list': [],
                'url_to_category': {},
            }
            failed_categories = []

            # Launch threaded workers
            with ThreadPoolExecutor(
                max_workers=MAX_WORKERS,
                thread_name_prefix='Scraper'
            ) as executor:
                futures = []
                for worker_id, chunk in enumerate(chunks):
                    future = executor.submit(
                        worker_scrape_categories,
                        worker_id, chunk,
                        results_lock, shared_results, failed_categories
                    )
                    futures.append(future)

                # Wait for all workers to complete
                for future in as_completed(futures):
                    try:
                        future.result()
                    except Exception as e:
                        logger.error(f"Worker raised exception: {e}")

            # Collect results from shared state
            self.product_list = shared_results['product_list']
            self.url_to_category = shared_results['url_to_category']
            self.failed_categories = failed_categories

            logger.info(f"\nThreaded pass complete.")
            logger.info(f"URLs collected: {len(set(self.product_list))}")
            logger.info(f"Categories failed: {len(self.failed_categories)}")

            # Retry failed categories with headed browser
            if self.failed_categories:
                self.retry_failed_categories(shared_results, results_lock)

            # Final deduplicate and save
            self.product_list = list(set(self.product_list))
            save_product_urls_to_file(shared_results, results_lock)

            logger.info("\n" + "=" * 70)
            logger.info("URL Collection Completed Successfully")
            logger.info(f"Total Unique Product URLs: {len(self.product_list)}")
            logger.info("Next step: Run 'python sync_products_page.py' to scrape product details")
            logger.info("=" * 70)

        except Exception as e:
            logger.error(f"\nCritical error during execution: {e}")
            import traceback
            traceback.print_exc()


# ===========================
# Main Entry Point
# ===========================

if __name__ == "__main__":
    scraper = RestaurantDepotScraper()
    scraper.run()
