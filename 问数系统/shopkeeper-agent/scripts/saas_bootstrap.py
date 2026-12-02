"""Generate isolated synthetic MySQL fixtures and random local-only credentials.

Never reads the legacy .env, SQL dumps, logs or customer data.
"""
import argparse
import json
import secrets
from pathlib import Path


def generate(runtime, port=13316):
    runtime.mkdir(parents=True, exist_ok=True)
    marker = runtime / 'teaching-catalog.json'
    if marker.exists():
        existing = runtime / 'mysql-init' / '001-teaching.sql'
        if existing.exists():
            content = existing.read_text(encoding='utf-8')
            if not content.startswith('SET NAMES utf8mb4;'):
                existing.write_text('SET NAMES utf8mb4;\n' + content, encoding='utf-8')
        return False
    sql_dir = runtime / 'mysql-init'
    sql_dir.mkdir(exist_ok=True)
    root_password = secrets.token_hex(24)
    catalog = {}
    statements = ['SET NAMES utf8mb4;']
    for slot, factor in [('A', 1), ('B', 10)]:
        raw = 'teach_' + slot.lower() + '_raw'
        statements.extend([
            f'CREATE DATABASE `{raw}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;',
            f'USE `{raw}`;',
            'CREATE TABLE dim_region(region_id INT PRIMARY KEY,region_name VARCHAR(20));',
            "INSERT INTO dim_region VALUES(1,'华北'),(2,'华东');",
            'CREATE TABLE dim_date(date_id INT PRIMARY KEY,full_date DATE);',
            "INSERT INTO dim_date VALUES(1,'2025-01-01'),(2,'2025-02-01'),(3,'2025-03-01');",
            'CREATE TABLE dim_product(product_id INT PRIMARY KEY,product_name VARCHAR(60),brand VARCHAR(30));',
            f"INSERT INTO dim_product VALUES(1,'教学{slot}-商品甲','教学{slot}-品牌甲'),(2,'教学{slot}-商品乙','教学{slot}-品牌乙');",
            'CREATE TABLE dim_customer(customer_id INT PRIMARY KEY,membership_level VARCHAR(20));',
            "INSERT INTO dim_customer VALUES(1,'普通'),(2,'会员');",
            'CREATE TABLE fact_order(order_id INT PRIMARY KEY,customer_id INT,product_id INT,date_id INT,region_id INT,order_quantity INT,order_amount DECIMAL(12,2));',
            f'INSERT INTO fact_order VALUES(1,1,1,1,1,1,{100*factor}),(2,2,2,2,1,2,{200*factor}),(3,1,1,3,2,6,{600*factor});',
        ])
        catalog[slot] = {}
        for scope in ['all', 'north']:
            schema = f'teach_{slot.lower()}_{scope}'
            username = f'read_{slot.lower()}_{scope}'
            password = secrets.token_hex(24)
            statements.append(f'CREATE DATABASE `{schema}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;')
            predicate = ' WHERE region_id=1' if scope == 'north' else ''
            statements.append(f'CREATE SQL SECURITY DEFINER VIEW `{schema}`.fact_order AS SELECT * FROM `{raw}`.fact_order{predicate};')
            for table, key in [('dim_region', 'region_id'), ('dim_date', 'date_id'), ('dim_product', 'product_id'), ('dim_customer', 'customer_id')]:
                statements.append(f'CREATE SQL SECURITY DEFINER VIEW `{schema}`.{table} AS SELECT d.* FROM `{raw}`.{table} d WHERE EXISTS(SELECT 1 FROM `{schema}`.fact_order f WHERE f.{key}=d.{key});')
            statements.append(f"CREATE USER '{username}'@'%' IDENTIFIED BY '{password}';")
            statements.append(f"GRANT SELECT ON `{schema}`.* TO '{username}'@'%';")
            catalog[slot][scope] = {'host': '127.0.0.1', 'port': port, 'user': username, 'password': password, 'database': schema}
    (sql_dir / '001-teaching.sql').write_text('\n'.join(statements), encoding='utf-8')
    (runtime / 'mysql.env').write_text('MYSQL_ROOT_PASSWORD=' + root_password + '\n', encoding='utf-8')
    marker.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')
    compose = f'''name: shopkeeper-saas-teaching
services:
  mysql:
    image: mysql:8.0
    restart: unless-stopped
    env_file: ./mysql.env
    ports:
      - "127.0.0.1:{port}:3306"
    volumes:
      - teaching_mysql:/var/lib/mysql
      - ./mysql-init:/docker-entrypoint-initdb.d:ro
    command: ["--character-set-server=utf8mb4", "--collation-server=utf8mb4_unicode_ci"]
volumes:
  teaching_mysql:
'''
    (runtime / 'compose.yaml').write_text(compose, encoding='utf-8')
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--runtime', type=Path, default=Path(__file__).resolve().parents[1] / '.saas-runtime')
    parser.add_argument('--port', type=int, default=13316)
    args = parser.parse_args()
    created = generate(args.runtime.resolve(), args.port)
    print('Teaching fixtures generated; secrets remain in the ignored runtime directory.' if created else 'Existing fixtures retained; no credentials rotated.')
