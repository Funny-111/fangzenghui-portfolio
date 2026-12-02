"""An isolated evaluation container, never the running application's data source."""
import datetime as dt
import json
import secrets

from .build_orders_v2 import FIXTURE, verify_freeze
from .reference import validate_dataset

TABLE_COLUMNS = {
    'fact_order':['order_id','customer_id','product_id','date_id','region_id','order_quantity','order_amount'],
    'dim_region':['region_id','region_name'], 'dim_date':['date_id','full_date'],
    'dim_product':['product_id','product_name','brand'], 'dim_customer':['customer_id','membership_level'],
}


def literal(value):
    if isinstance(value,str):
        return "'"+value.replace('\\','\\\\').replace("'","''")+"'"
    return str(value)


def insert(table, rows):
    return 'INSERT INTO '+table+' VALUES '+','.join('('+','.join(literal(v) for v in row)+')' for row in rows)+';'


def prepare(runtime, port=13317):
    verify_freeze()
    runtime.mkdir(parents=True,exist_ok=True)
    if (runtime/'catalog.json').exists():
        raise ValueError('Evaluation runtime already exists; retained unchanged.')
    data = validate_dataset(json.loads((FIXTURE/'dataset.json').read_text(encoding='utf-8')))
    init = runtime/'mysql-init'; init.mkdir(exist_ok=True)
    sql = ['SET NAMES utf8mb4;']
    catalog = {}
    for tenant, orders in data['orders'].items():
        raw = f'eval_{tenant.lower()}_raw'
        sql += [f'CREATE DATABASE `{raw}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;',f'USE `{raw}`;',
                'CREATE TABLE dim_region(region_id INT PRIMARY KEY,region_name VARCHAR(30) NOT NULL);',
                'CREATE TABLE dim_date(date_id INT PRIMARY KEY,full_date DATE NOT NULL UNIQUE);',
                'CREATE TABLE dim_product(product_id INT PRIMARY KEY,product_name VARCHAR(60) NOT NULL,brand VARCHAR(30) NOT NULL);',
                'CREATE TABLE dim_customer(customer_id INT PRIMARY KEY,membership_level VARCHAR(30) NOT NULL);',
                'CREATE TABLE fact_order(order_id INT PRIMARY KEY,customer_id INT NOT NULL,product_id INT NOT NULL,date_id INT NOT NULL,region_id INT NOT NULL,order_quantity INT NOT NULL CHECK(order_quantity>0),order_amount DECIMAL(12,2) NOT NULL CHECK(order_amount>=0),FOREIGN KEY(customer_id) REFERENCES dim_customer(customer_id),FOREIGN KEY(product_id) REFERENCES dim_product(product_id),FOREIGN KEY(date_id) REFERENCES dim_date(date_id),FOREIGN KEY(region_id) REFERENCES dim_region(region_id));',
                insert('dim_region',data['regions']),insert('dim_product',data['products']),insert('dim_customer',data['customers'])]
        dates = sorted({row[1] for row in orders})
        sql += [insert('dim_date',[[int(date.replace('-','')),date] for date in dates]),
                insert('fact_order',[[row[0],row[3],row[4],int(row[1].replace('-','')),row[2],row[5],row[6]] for row in orders])]
        catalog[tenant] = {}
        for scope in ['all','north']:
            schema = f'eval_{tenant.lower()}_{scope}'; user = f'eval_read_{tenant.lower()}_{scope}'; password = secrets.token_hex(24)
            sql += [f'CREATE DATABASE `{schema}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;',
                    f'CREATE SQL SECURITY DEFINER VIEW `{schema}`.fact_order AS SELECT * FROM `{raw}`.fact_order'+(' WHERE region_id=1;' if scope=='north' else ';')]
            for table, key in [('dim_region','region_id'),('dim_date','date_id'),('dim_product','product_id'),('dim_customer','customer_id')]:
                sql.append(f'CREATE SQL SECURITY DEFINER VIEW `{schema}`.{table} AS SELECT d.* FROM `{raw}`.{table} d WHERE EXISTS(SELECT 1 FROM `{schema}`.fact_order f WHERE f.{key}=d.{key});')
            sql += [f"CREATE USER '{user}'@'%' IDENTIFIED BY '{password}';",f"GRANT SELECT ON `{schema}`.* TO '{user}'@'%';"]
            catalog[tenant][scope] = {'host':'127.0.0.1','port':port,'user':user,'password':password,'database':schema}
    (init/'001-evaluation.sql').write_text('\n'.join(sql),encoding='utf-8')
    (runtime/'mysql.env').write_text('MYSQL_ROOT_PASSWORD='+secrets.token_hex(24)+'\n',encoding='utf-8')
    (runtime/'catalog.json').write_text(json.dumps(catalog,ensure_ascii=False,indent=2),encoding='utf-8')
    (runtime/'compose.yaml').write_text(f'''name: shopkeeper-saas-eval-v2
services:
  mysql:
    image: mysql:8.0
    env_file: ./mysql.env
    ports: ["127.0.0.1:{port}:3306"]
    volumes:
      - evaluation_mysql:/var/lib/mysql
      - ./mysql-init:/docker-entrypoint-initdb.d:ro
    command: ["--character-set-server=utf8mb4", "--collation-server=utf8mb4_unicode_ci"]
volumes:
  evaluation_mysql:
''',encoding='utf-8')
    print('Isolated evaluation runtime prepared; credentials are not printed.')
