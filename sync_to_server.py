"""
Sync products from local lafood_db to the DigitalOcean server database.
Reads local DB credentials from .env and server credentials from .env copy.
Uses UPSERT (INSERT ON DUPLICATE KEY UPDATE) by URL to avoid data loss.
"""

import pymysql
import pymysql.cursors
import ssl
import logging
from dotenv import dotenv_values

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Load credentials
local_config = dotenv_values(".env")
server_config = dotenv_values(".env copy")

# Local DB connection settings
LOCAL_DB = {
    'host': local_config.get('MYSQL_HOST', 'localhost'),
    'user': local_config.get('MYSQL_USER', 'root'),
    'password': local_config.get('MYSQL_PASSWORD', ''),
    'database': local_config.get('MYSQL_DATABASE', 'lafood_db'),
    'port': int(local_config.get('MYSQL_PORT', 3306)),
    'charset': 'utf8mb4',
    'cursorclass': pymysql.cursors.DictCursor,
}

# Server DB connection settings
SERVER_DB = {
    'host': server_config.get('MYSQL_HOST'),
    'user': server_config.get('MYSQL_USER'),
    'password': server_config.get('MYSQL_PASSWORD'),
    'database': server_config.get('MYSQL_DATABASE'),
    'port': int(server_config.get('MYSQL_PORT', 25060)),
    'charset': 'utf8mb4',
    'cursorclass': pymysql.cursors.DictCursor,
}

# Add SSL for server connection
if server_config.get('MYSQL_SSL', '').lower() == 'true':
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    SERVER_DB['ssl'] = ssl_context

BATCH_SIZE = 100

CREATE_PRODUCTS_TABLE = """
CREATE TABLE IF NOT EXISTS `products` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `product_name` varchar(500) NOT NULL,
  `category` varchar(10) DEFAULT NULL,
  `brand_name` varchar(255) DEFAULT NULL,
  `product_code` int(25) DEFAULT NULL,
  `upc_code` varchar(255) DEFAULT NULL,
  `bin_code` int(25) DEFAULT NULL,
  `unit_price` varchar(255) DEFAULT NULL,
  `case_price` varchar(255) DEFAULT NULL,
  `discounted_unit_price` varchar(255) DEFAULT NULL,
  `discounted_case_price` varchar(255) DEFAULT NULL,
  `unit_size` varchar(255) DEFAULT NULL,
  `case_size` varchar(255) DEFAULT NULL,
  `availability` varchar(255) DEFAULT NULL,
  `offer_info` varchar(255) DEFAULT NULL,
  `sale_flag` varchar(255) DEFAULT NULL,
  `product_percentage` varchar(255) DEFAULT NULL,
  `img_name` varchar(255) DEFAULT NULL,
  `img_url` varchar(255) DEFAULT NULL,
  `url` varchar(255) NOT NULL DEFAULT '',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `popular_product` varchar(10) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_url` (`url`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
"""

# Add unique index on url if table already exists (safe to run multiple times)
ADD_UNIQUE_INDEX = """
ALTER TABLE `products` ADD UNIQUE INDEX `uk_url` (`url`)
"""

# Fix NOT NULL columns on existing server table
FIX_COLUMNS_SQL = [
    "ALTER TABLE `products` MODIFY `discounted_unit_price` varchar(255) DEFAULT NULL",
    "ALTER TABLE `products` MODIFY `discounted_case_price` varchar(255) DEFAULT NULL",
    "ALTER TABLE `products` MODIFY `img_url` varchar(255) DEFAULT NULL",
    "ALTER TABLE `products` MODIFY `url` varchar(255) DEFAULT ''",
    "ALTER TABLE `products` MODIFY `product_name` varchar(500) DEFAULT NULL",
]

UPSERT_SQL = """
INSERT INTO `products` (
    product_name, category, brand_name, product_code, upc_code, bin_code,
    unit_price, case_price, discounted_unit_price, discounted_case_price,
    unit_size, case_size, availability, offer_info, sale_flag,
    product_percentage, img_name, img_url, url, created_at, popular_product
) VALUES (
    %(product_name)s, %(category)s, %(brand_name)s, %(product_code)s,
    %(upc_code)s, %(bin_code)s, %(unit_price)s, %(case_price)s,
    %(discounted_unit_price)s, %(discounted_case_price)s, %(unit_size)s,
    %(case_size)s, %(availability)s, %(offer_info)s, %(sale_flag)s,
    %(product_percentage)s, %(img_name)s, %(img_url)s, %(url)s,
    %(created_at)s, %(popular_product)s
)
ON DUPLICATE KEY UPDATE
    product_name = VALUES(product_name),
    category = VALUES(category),
    brand_name = VALUES(brand_name),
    product_code = VALUES(product_code),
    upc_code = VALUES(upc_code),
    bin_code = VALUES(bin_code),
    unit_price = VALUES(unit_price),
    case_price = VALUES(case_price),
    discounted_unit_price = VALUES(discounted_unit_price),
    discounted_case_price = VALUES(discounted_case_price),
    unit_size = VALUES(unit_size),
    case_size = VALUES(case_size),
    availability = VALUES(availability),
    offer_info = VALUES(offer_info),
    sale_flag = VALUES(sale_flag),
    product_percentage = VALUES(product_percentage),
    img_name = VALUES(img_name),
    img_url = VALUES(img_url),
    created_at = VALUES(created_at),
    popular_product = VALUES(popular_product)
"""

COLUMNS = [
    'product_name', 'category', 'brand_name', 'product_code', 'upc_code',
    'bin_code', 'unit_price', 'case_price', 'discounted_unit_price',
    'discounted_case_price', 'unit_size', 'case_size', 'availability',
    'offer_info', 'sale_flag', 'product_percentage', 'img_name', 'img_url',
    'url', 'created_at', 'popular_product'
]


def sanitize_row(row):
    """Clean up a product row: convert None to '' for all string columns."""
    clean = {}
    # These columns are INT - keep None as NULL
    int_cols = {'product_code', 'bin_code'}

    for col in COLUMNS:
        val = row.get(col)

        # Convert None to '' for all string columns
        if val is None and col not in int_cols:
            val = ''

        # Truncate offer_info to fit varchar(255)
        if col == 'offer_info' and isinstance(val, str) and len(val) > 255:
            val = val[:255]

        clean[col] = val
    return clean


def fetch_local_products():
    """Fetch all products from local database."""
    logger.info("Connecting to local database...")
    conn = pymysql.connect(**LOCAL_DB)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) as cnt FROM products")
            count = cursor.fetchone()['cnt']
            logger.info(f"Found {count} products in local database")

            cursor.execute("SELECT * FROM products ORDER BY id")
            products = cursor.fetchall()
            return products
    finally:
        conn.close()


def sync_to_server(products):
    """Create products table on server and upsert all products by URL."""
    logger.info("Connecting to server database...")
    conn = pymysql.connect(**SERVER_DB)
    try:
        with conn.cursor() as cursor:
            # Create table if it doesn't exist
            logger.info("Creating products table on server (if not exists)...")
            cursor.execute(CREATE_PRODUCTS_TABLE)
            conn.commit()

            # Fix NOT NULL constraints on existing table
            logger.info("Fixing column constraints on server table...")
            for sql in FIX_COLUMNS_SQL:
                try:
                    cursor.execute(sql)
                    conn.commit()
                except pymysql.MySQLError:
                    pass  # Column may already be correct

            # Ensure unique index on url exists
            try:
                cursor.execute(ADD_UNIQUE_INDEX)
                conn.commit()
                logger.info("Added unique index on url column")
            except pymysql.err.OperationalError as e:
                if 'Duplicate key name' in str(e) or 'Duplicate entry' in str(e):
                    logger.info("Unique index on url already exists")
                else:
                    raise

            # Get current server count
            cursor.execute("SELECT COUNT(*) as cnt FROM products")
            server_count = cursor.fetchone()['cnt']
            logger.info(f"Server currently has {server_count} products")

            # Upsert in batches (insert new, update existing by URL)
            total = len(products)
            processed = 0
            errors = 0
            for i in range(0, total, BATCH_SIZE):
                batch = products[i:i + BATCH_SIZE]
                rows = [sanitize_row(row) for row in batch]
                try:
                    cursor.executemany(UPSERT_SQL, rows)
                    conn.commit()
                except pymysql.MySQLError as e:
                    logger.error(f"Batch error at offset {i}: {e}")
                    conn.rollback()
                    # Fallback: insert one by one to skip bad rows
                    for row in rows:
                        try:
                            cursor.execute(UPSERT_SQL, row)
                            conn.commit()
                        except pymysql.MySQLError as e2:
                            logger.error(f"  Row error (url={row.get('url', '?')}): {e2}")
                            conn.rollback()
                            errors += 1
                processed += len(batch)
                logger.info(f"Processed {processed}/{total} products")

            # Final count
            cursor.execute("SELECT COUNT(*) as cnt FROM products")
            final_count = cursor.fetchone()['cnt']
            logger.info(f"Sync complete: {processed} processed, {errors} errors")
            logger.info(f"Server products: {server_count} before -> {final_count} after")
    finally:
        conn.close()


def main():
    products = fetch_local_products()
    if not products:
        logger.warning("No products found in local database. Nothing to sync.")
        return
    sync_to_server(products)


if __name__ == "__main__":
    main()
