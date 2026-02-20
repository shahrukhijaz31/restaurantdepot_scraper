
import json
import os
import ssl
from datetime import datetime
from time import sleep
import pymysql
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

load_dotenv()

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

# Cache expiration in hours (products older than this will be re-scraped)
CACHE_EXPIRATION_HOURS = 24

BASE_URL = "https://member.restaurantdepot.com"
JSON_FILE = "product_urls.json"


# ===========================
# Product Page Scraper Class
# ===========================

class ProductPageScraper:
    """
    Scraper for individual product pages with caching support.
    """

    def __init__(self):
        """Initialize the scraper."""
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None

        # MySQL connection
        self.conn = None
        self.cursor = None

        # Statistics
        self.total_products = 0
        self.scraped_count = 0
        self.updated_count = 0
        self.inserted_count = 0
        self.failed_count = 0
        self.skipped_count = 0  # Products that were up-to-date (not re-scraped)

    def initialize_browser(self):
        """Initialize Playwright and browser."""
        print("Initializing Playwright and browser...")
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=True, args=['--no-sandbox'])
        self.context = self.browser.new_context(viewport={'width': 1920, 'height': 1080})
        self.page = self.context.new_page()
        print("Browser initialized successfully.")

    def initialize_database(self):
        """Initialize MySQL database connection."""
        try:
            print("Connecting to MySQL database...")
            connect_kwargs = {
                'host': MYSQL_HOST,
                'user': MYSQL_USER,
                'password': MYSQL_PASSWORD,
                'database': MYSQL_DATABASE,
                'port': MYSQL_PORT,
                'charset': 'utf8mb4',
                'cursorclass': pymysql.cursors.DictCursor,
            }
            if os.getenv('MYSQL_SSL', 'false').lower() == 'true':
                ssl_context = ssl.create_default_context()
                connect_kwargs['ssl'] = ssl_context
            self.conn = pymysql.connect(**connect_kwargs)
            self.cursor = self.conn.cursor()
            print("MySQL connection established successfully.")
        except pymysql.MySQLError as e:
            print(f"Error connecting to MySQL: {e}")
            self.conn, self.cursor = None, None

    def import_urls_from_json(self):
        """Import product URLs from product_urls.json into the database if empty."""
        if not self.conn or not self.cursor:
            return

        # Check if database already has products
        self.cursor.execute("SELECT COUNT(*) as cnt FROM products")
        count = self.cursor.fetchone()['cnt']
        if count > 0:
            print(f"  Database already has {count} products, skipping JSON import.")
            return

        # Load JSON file
        if not os.path.exists(JSON_FILE):
            print(f"  {JSON_FILE} not found, skipping import.")
            return

        with open(JSON_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)

        products = data.get('products', [])
        if not products:
            print("  No products found in JSON file.")
            return

        print(f"  Importing {len(products)} URLs from {JSON_FILE} into database...")
        imported = 0
        for product in products:
            url = product.get('url', '')
            category = product.get('category', '')

            # Build full URL
            if url.startswith('/'):
                full_url = BASE_URL + url
            elif not url.startswith('http'):
                full_url = BASE_URL + '/' + url
            else:
                full_url = url

            # Check for duplicate
            self.cursor.execute("SELECT id FROM products WHERE url = %s", (full_url,))
            if self.cursor.fetchone():
                continue

            self.cursor.execute(
                "INSERT INTO products (url, category) VALUES (%s, %s)",
                (full_url, category)
            )
            imported += 1

        self.conn.commit()
        print(f"  Imported {imported} product URLs into database.")

    def check_session_expired(self):
        """Check if the session has expired."""
        try:
            sleep(2)
            current_url = self.page.url
            if "login.restaurantdepot.com" in current_url:
                return True

            oauth_indicators = ["oauth2", "/authorize", "sso/auth", "b2c_1a_verifymember"]
            if any(indicator in current_url.lower() for indicator in oauth_indicators):
                return True

            page_content = self.page.content(timeout=5000)
            sign_in_texts = ["sign in with your email", "sign in to your account", "enter your email"]
            if any(text in page_content.lower() for text in sign_in_texts):
                return True

            return False
        except Exception:
            return False

    def perform_login(self):
        """Perform login."""
        print("Performing login...")
        try:
            self.page.goto(
                'https://member.restaurantdepot.com/rest/sso/auth/restaurantdepot/init?'
                'return_to=https%3A%2F%2Fwww.restaurantdepot.com%2F'
            )
            self.page.wait_for_load_state('networkidle', timeout=60000)
            self.page.locator('input#email').fill(LOGIN_EMAIL)
            sleep(1)
            self.page.locator('input#password').fill(LOGIN_PASSWORD)
            sleep(2)
            self.page.locator('button[type="submit"]').click()

            # Wait for OAuth redirect to complete
            self.page.wait_for_url(
                lambda url: "restaurantdepot.com" in url and "login.restaurantdepot.com" not in url,
                timeout=60000
            )
            sleep(2)

            print("Login successful.")
            return True
        except Exception as e:
            print(f"Login failed: {e}")
            return False

    def scrape_product(self, url, category_name):
        """Scrape a single product page and extract all fields matching DB columns."""
        print(f"Scraping: {url}")

        try:
            # Navigate to product page
            self.page.goto(url, timeout=60000)
            sleep(2)

            # Check if session expired
            if self.check_session_expired():
                print("  Session expired, re-logging in...")
                if not self.perform_login():
                    print(f"  Login failed, skipping product")
                    return None
                self.page.goto(url, timeout=60000)
                sleep(2)

            # --- PRODUCT NAME ---
            title = None
            try:
                title_el = self.page.locator("div#item_details h1 span").first
                title = title_el.text_content(timeout=5000).strip() if title_el.count() > 0 else None
            except Exception:
                pass

            if not title:
                print(f"  Could not find title for {url}, skipping.")
                return None

            # --- JSON-LD STRUCTURED DATA (brand, availability, price) ---
            brand_name = None
            availability = None
            json_ld_price = None
            try:
                json_ld_text = self.page.evaluate('''
                    () => {
                        const script = document.querySelector('script[type="application/ld+json"]');
                        return script ? script.textContent : null;
                    }
                ''')

                if json_ld_text:
                    data = json.loads(json_ld_text)
                    graph = data.get("@graph", [])
                    if graph and len(graph) > 0:
                        product_ld = graph[0]
                        brand_obj = product_ld.get("brand", {})
                        if isinstance(brand_obj, dict):
                            brand_name = brand_obj.get("name", "")
                        elif isinstance(brand_obj, str):
                            brand_name = brand_obj

                        offers = product_ld.get("offers", {})
                        if isinstance(offers, dict):
                            avail_str = offers.get("availability", "")
                            availability = "1" if "InStock" in str(avail_str) else "0"
                            json_ld_price = offers.get("price")

                    print(f"  Brand: {brand_name}, Availability: {availability}")
            except Exception as e:
                print(f"  Error extracting JSON-LD: {e}")

            if brand_name is None and title and "-" in title:
                brand_name = title.split("-", 1)[0].strip()

            if availability is None:
                availability = "1"

            # --- HELPER: extract text after label ---
            def get_text_after_colon(label):
                try:
                    xpath = f"//*[contains(text(), '{label}:')]"
                    result = self.page.evaluate(f'''
                        () => {{
                            const element = document.evaluate("{xpath}", document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
                            return element ? element.textContent : null;
                        }}
                    ''')
                    if result and f"{label}:" in result:
                        parts = result.split(f"{label}:")
                        if len(parts) > 1:
                            return parts[1].strip()
                    return None
                except Exception:
                    return None

            # --- ITEM CODE / UPC CODE ---
            item_code = get_text_after_colon("Item")
            upc_code = get_text_after_colon("UPC")

            # --- BIN CODE ---
            bin_code = None
            try:
                xpath = "//*[contains(text(), 'Bin -')]"
                bin_text = self.page.evaluate(f'''
                    () => {{
                        const element = document.evaluate("{xpath}", document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
                        return element ? element.textContent : null;
                    }}
                ''')
                if bin_text and "Bin -" in bin_text:
                    parts = bin_text.split("Bin -")
                    if len(parts) > 1:
                        bin_code = parts[1].strip()
                        print(f"  Bin code: {bin_code}")
            except Exception as e:
                print(f"  Error extracting bin code: {e}")

            # --- UNIT PRICE + DISCOUNTED UNIT PRICE ---
            unit_price = None
            discounted_unit_price = None
            try:
                price_data = self.page.evaluate('''
                    () => {
                        // Look for the single/unit price section
                        const priceContainer = document.querySelector('div#item_details');
                        if (!priceContainer) return null;

                        let currentPrice = null;
                        let originalPrice = null;

                        // Method 1: Look for "Current price:" text
                        const allElements = priceContainer.querySelectorAll('*');
                        for (const el of allElements) {
                            const text = el.textContent.trim();
                            if (text.includes('Current price:') && el.children.length === 0) {
                                const parts = text.split('Current price:');
                                if (parts[1]) currentPrice = parts[1].trim();
                            }
                            if (text.includes('Original price:') && el.children.length === 0) {
                                const parts = text.split('Original price:');
                                if (parts[1]) originalPrice = parts[1].trim();
                            }
                        }

                        // Method 2: Look for price spans with $ sign near the top
                        if (!currentPrice) {
                            const priceSpans = priceContainer.querySelectorAll('span');
                            for (const span of priceSpans) {
                                const text = span.textContent.trim();
                                if (text.match(/^\\$\\d+\\.\\d{2}$/) && !currentPrice) {
                                    currentPrice = text;
                                    break;
                                }
                            }
                        }

                        return { currentPrice, originalPrice };
                    }
                ''')

                if price_data:
                    if price_data.get('currentPrice'):
                        unit_price = price_data['currentPrice']
                        print(f"  Unit price: {unit_price}")
                    if price_data.get('originalPrice'):
                        discounted_unit_price = price_data['originalPrice']
                        print(f"  Discounted unit price: {discounted_unit_price}")

                # Fallback to JSON-LD price
                if not unit_price and json_ld_price:
                    unit_price = f"${json_ld_price}"
                    print(f"  Unit price (from JSON-LD): {unit_price}")

            except Exception as e:
                print(f"  Error extracting unit price: {e}")

            # --- CASE PRICE + DISCOUNTED CASE PRICE + CASE SIZE ---
            case_price = None
            discounted_case_price = None
            unit_size = None
            case_size = None
            try:
                case_data = self.page.evaluate('''
                    () => {
                        const divs = Array.from(document.querySelectorAll('div'));
                        const caseDiv = divs.find(div =>
                            div.textContent.trim().startsWith('Case of') &&
                            div.children.length === 0
                        );

                        if (!caseDiv) return null;

                        const caseText = caseDiv.textContent.trim();
                        const parentDiv = caseDiv.parentElement;
                        if (!parentDiv) return null;

                        const spans = Array.from(parentDiv.querySelectorAll('span'));

                        return {
                            caseText: caseText,
                            firstSpan: spans[0] ? spans[0].textContent.trim() : null,
                            secondSpan: spans[1] ? spans[1].textContent.trim() : null,
                            totalSpans: spans.length
                        };
                    }
                ''')

                if case_data:
                    case_text = case_data.get('caseText', '')
                    if "Case of" in case_text:
                        case_size = case_text.replace("Case of", "").strip()
                        unit_size = case_size
                        print(f"  Case size: {case_size}")

                    if case_data.get('firstSpan'):
                        case_price = case_data['firstSpan']
                        print(f"  Case price: {case_price}")

                    if case_data.get('secondSpan'):
                        discounted_case_price = case_data['secondSpan']
                        print(f"  Discounted case price: {discounted_case_price}")

            except Exception as e:
                print(f"  Error extracting case info: {e}")

            # --- SALE FLAG / OFFER INFO / PRODUCT PERCENTAGE ---
            offer_info = None
            sale_flag = "0"
            product_percentage = None
            try:
                sale_data = self.page.evaluate('''
                    () => {
                        const results = { offerText: null, percentage: null, hasSale: false };

                        // Look for sale badge/tag elements specifically within product details
                        const itemDetails = document.querySelector('div#item_details');
                        if (!itemDetails) return results;

                        // Look for percentage savings text like "Save 10%" or "10% off"
                        const allText = itemDetails.innerText;
                        const percentMatch = allText.match(/(\\d+)\\s*%/);
                        if (percentMatch) {
                            results.percentage = percentMatch[1];
                            results.hasSale = true;
                        }

                        // Look for sale/promo badges
                        const badges = itemDetails.querySelectorAll('[class*="badge"], [class*="sale"], [class*="promo"], [class*="tag"], [class*="offer"]');
                        for (const badge of badges) {
                            const text = badge.textContent.trim();
                            if (text && text.length < 100 && text.length > 0) {
                                results.offerText = text;
                                results.hasSale = true;
                                break;
                            }
                        }

                        // Look for "Sale" or "Save" text in small elements
                        const smallEls = itemDetails.querySelectorAll('span, small, em, strong, b');
                        for (const el of smallEls) {
                            const text = el.textContent.trim().toLowerCase();
                            if ((text.includes('sale') || text.includes('save')) && el.children.length === 0 && text.length < 80) {
                                if (!results.offerText) {
                                    results.offerText = el.textContent.trim();
                                }
                                results.hasSale = true;
                                break;
                            }
                        }

                        return results;
                    }
                ''')

                if sale_data:
                    if sale_data.get('hasSale'):
                        sale_flag = "1"
                    if sale_data.get('offerText'):
                        offer_info = sale_data['offerText'][:255]
                        print(f"  Offer info: {offer_info}")
                    if sale_data.get('percentage'):
                        product_percentage = sale_data['percentage']
                        print(f"  Product percentage: {product_percentage}")

            except Exception as e:
                print(f"  Error extracting sale info: {e}")

            # --- PRODUCT IMAGE ---
            img_url = None
            img_name = None
            try:
                img_data = self.page.evaluate('''
                    () => {
                        // Look for product image in item_details section
                        const itemDetails = document.querySelector('div#item_details');
                        if (itemDetails) {
                            const img = itemDetails.querySelector('img[src*="cloudfront"], img[src*="product-image"]');
                            if (img) return img.src;
                        }

                        // Fallback: look for any large product image
                        const imgs = document.querySelectorAll('img[src*="cloudfront"], img[src*="product-image"]');
                        for (const img of imgs) {
                            if (img.src && img.src.includes('large_')) return img.src;
                        }

                        // Last fallback: any image in item_details
                        if (itemDetails) {
                            const img = itemDetails.querySelector('img');
                            if (img && img.src) return img.src;
                        }

                        return null;
                    }
                ''')

                if img_data:
                    img_url = img_data
                    img_name = img_url.split("/")[-1].split("?")[0]
                    print(f"  Image: {img_name}")
            except Exception:
                pass

            # --- POPULAR PRODUCT ---
            popular_product = None
            try:
                popular_data = self.page.evaluate('''
                    () => {
                        const body = document.body.innerText.toLowerCase();
                        // Check for popular/bestseller/trending badges
                        const indicators = ['popular', 'best seller', 'bestseller', 'trending', 'top rated'];
                        for (const ind of indicators) {
                            if (body.includes(ind)) return '1';
                        }
                        return null;
                    }
                ''')
                popular_product = popular_data
            except Exception:
                pass

            product_data = {
                'url': url,
                'category': category_name,
                'product_name': title,
                'brand_name': brand_name,
                'product_code': item_code,
                'upc_code': upc_code,
                'bin_code': bin_code,
                'unit_price': unit_price,
                'case_price': case_price,
                'discounted_unit_price': discounted_unit_price,
                'discounted_case_price': discounted_case_price,
                'unit_size': unit_size,
                'case_size': case_size,
                'availability': availability,
                'offer_info': offer_info,
                'sale_flag': sale_flag,
                'product_percentage': product_percentage,
                'img_name': img_name,
                'img_url': img_url,
                'popular_product': popular_product,
            }

            return product_data

        except Exception as e:
            print(f"  Failed to scrape product {url}. Error: {e}")
            return None

    def update_product_in_database(self, product_data):
        """
        Check if product exists in database by URL:
        - If EXISTS: UPDATE all product data
        - If NOT EXISTS: INSERT new product with all data
        """
        if not self.conn or not self.cursor:
            print("  DB: No database connection available")
            return False

        # Skip products with no product_name
        if not product_data.get('product_name'):
            print(f"  DB: Skipping - product_name not found for {product_data.get('url')}")
            return False

        try:
            # Step 1: Check if product URL already exists in database
            check_sql = "SELECT id, product_name FROM products WHERE url = %s"
            self.cursor.execute(check_sql, (product_data['url'],))
            existing_record = self.cursor.fetchone()

            if existing_record:
                # Product EXISTS - UPDATE all fields
                print(f"  DB: Product exists (ID: {existing_record['id']}) - Updating...")

                update_sql = """
                    UPDATE products
                    SET product_name = %s, category = %s, brand_name = %s,
                        product_code = %s, upc_code = %s, bin_code = %s,
                        unit_price = %s, case_price = %s,
                        discounted_unit_price = %s, discounted_case_price = %s,
                        unit_size = %s, case_size = %s, availability = %s,
                        offer_info = %s, sale_flag = %s, product_percentage = %s,
                        img_name = %s, img_url = %s, popular_product = %s
                    WHERE url = %s
                """
                values = (
                    product_data['product_name'],
                    product_data['category'],
                    product_data['brand_name'],
                    product_data['product_code'],
                    product_data['upc_code'],
                    product_data['bin_code'],
                    product_data['unit_price'],
                    product_data['case_price'],
                    product_data['discounted_unit_price'],
                    product_data['discounted_case_price'],
                    product_data['unit_size'],
                    product_data['case_size'],
                    product_data['availability'],
                    product_data['offer_info'],
                    product_data['sale_flag'],
                    product_data['product_percentage'],
                    product_data['img_name'],
                    product_data['img_url'],
                    product_data['popular_product'],
                    product_data['url']
                )
                self.cursor.execute(update_sql, values)
                self.updated_count += 1
                print(f"  DB: [OK] Updated existing product")

            else:
                # Product NOT EXISTS - INSERT new record
                print(f"  DB: Product not found - Inserting...")

                insert_sql = """
                    INSERT INTO products (
                        product_name, category, brand_name, product_code, upc_code,
                        bin_code, unit_price, case_price,
                        discounted_unit_price, discounted_case_price,
                        unit_size, case_size, availability,
                        offer_info, sale_flag, product_percentage,
                        img_name, img_url, url, popular_product
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """
                values = (
                    product_data['product_name'],
                    product_data['category'],
                    product_data['brand_name'],
                    product_data['product_code'],
                    product_data['upc_code'],
                    product_data['bin_code'],
                    product_data['unit_price'],
                    product_data['case_price'],
                    product_data['discounted_unit_price'],
                    product_data['discounted_case_price'],
                    product_data['unit_size'],
                    product_data['case_size'],
                    product_data['availability'],
                    product_data['offer_info'],
                    product_data['sale_flag'],
                    product_data['product_percentage'],
                    product_data['img_name'],
                    product_data['img_url'],
                    product_data['url'],
                    product_data['popular_product'],
                )
                self.cursor.execute(insert_sql, values)
                self.inserted_count += 1
                print(f"  DB: [OK] Inserted new product")

            # Commit the transaction
            self.conn.commit()
            return True

        except pymysql.MySQLError as e:
            print(f"  DB Error: {e}")
            self.conn.rollback()
            return False
        except Exception as e:
            print(f"  Error during DB operation: {e}")
            self.conn.rollback()
            return False

    def get_products_from_database(self):
        """Get all product URLs from database that need to be scraped or updated."""
        if not self.conn or not self.cursor:
            return []

        try:
            # First, check which columns exist in the products table
            self.cursor.execute("SHOW COLUMNS FROM products")
            columns = [col['Field'] for col in self.cursor.fetchall()]
            has_updated_at = 'updated_at' in columns
            has_product_name = 'product_name' in columns

            # Build query based on available columns
            if has_product_name:
                if has_updated_at:
                    select_sql = "SELECT url, category, product_name, updated_at FROM products WHERE url IS NOT NULL"
                else:
                    select_sql = "SELECT url, category, product_name FROM products WHERE url IS NOT NULL"
            else:
                select_sql = "SELECT url, category FROM products WHERE url IS NOT NULL"

            self.cursor.execute(select_sql)
            all_products = self.cursor.fetchall()

            print(f"\nDatabase Check:")
            print(f"  Total products in database: {len(all_products)}")

            # Filter products that need scraping
            products_to_scrape = []

            if has_product_name:
                for product in all_products:
                    # If no product_name, it needs scraping
                    if not product.get('product_name'):
                        products_to_scrape.append(product)
                    # If has updated_at column and it's old (>24 hours), needs refresh
                    elif has_updated_at and product.get('updated_at'):
                        updated_time = product['updated_at']
                        if isinstance(updated_time, str):
                            updated_time = datetime.strptime(updated_time, "%Y-%m-%d %H:%M:%S")
                        age_hours = (datetime.now() - updated_time).total_seconds() / 3600
                        if age_hours > CACHE_EXPIRATION_HOURS:
                            products_to_scrape.append(product)
                    elif not has_updated_at:
                        products_to_scrape.append(product)
            else:
                products_to_scrape = all_products

            print(f"  Products needing scrape/update: {len(products_to_scrape)}")
            print(f"  Products up-to-date: {len(all_products) - len(products_to_scrape)}")

            if not has_updated_at:
                print(f"  [INFO] Add 'updated_at' column for automatic refresh tracking")

            return products_to_scrape
        except Exception as e:
            print(f"Error fetching products from database: {e}")
            import traceback
            traceback.print_exc()
            return []

    def scrape_all_products(self):
        """Main method to scrape all products from database."""
        print("\n" + "=" * 70)
        print("Product Page Scraper - Starting")
        print("=" * 70)
        print("\nHow this works:")
        print("1. Reads product URLs from database")
        print("2. Scrapes each product page for detailed information")
        print("3. For each product:")
        print("   - If URL EXISTS in DB -> UPDATE all data")
        print("   - If URL NOT EXISTS -> INSERT new product")
        print("=" * 70)

        # Import URLs from JSON if database is empty
        self.import_urls_from_json()

        # Get products from database
        products = self.get_products_from_database()
        self.total_products = len(products)

        if self.total_products == 0:
            print("\n[WARNING] No products found in database to scrape.")
            print("Run 'python restaurant_depot_scraper.py' first to collect URLs.")
            return

        print(f"\n[SUCCESS] Found {self.total_products} products to process")
        print("Starting product scraping...")

        # Login first
        if not self.perform_login():
            print("Failed to login. Aborting.")
            return

        # Scrape each product
        for idx, product in enumerate(products, 1):
            url = product['url']
            category = product.get('category', 'Unknown')

            print(f"\n[{idx}/{self.total_products}] Category: {category}")

            product_data = self.scrape_product(url, category)

            if product_data:
                if self.update_product_in_database(product_data):
                    self.scraped_count += 1
                else:
                    self.failed_count += 1
            else:
                self.failed_count += 1

        # Print summary
        print("\n" + "=" * 70)
        print("Scraping Complete - Summary")
        print("=" * 70)
        print(f"Total products processed: {self.total_products}")
        print(f"Successfully scraped: {self.scraped_count}")
        print(f"  - Updated existing: {self.updated_count}")
        print(f"  - Inserted new: {self.inserted_count}")
        print(f"Failed: {self.failed_count}")
        print("=" * 70)

    def cleanup(self):
        """Close all connections and resources."""
        print("\n--- Cleaning up resources ---")
        if self.cursor:
            self.cursor.close()
        if self.conn:
            self.conn.close()
        print("MySQL connection closed.")

        if self.context:
            self.context.close()
        if self.browser:
            self.browser.close()
        if self.playwright:
            self.playwright.stop()
        print("Browser closed.")

    def run(self):
        """Main execution method."""
        try:
            self.initialize_browser()
            self.initialize_database()
            self.scrape_all_products()
        except Exception as e:
            print(f"\n!!! A critical error occurred: {e}")
            import traceback
            traceback.print_exc()
        finally:
            self.cleanup()


# ===========================
# Main Entry Point
# ===========================

if __name__ == "__main__":
    scraper = ProductPageScraper()
    scraper.run()
