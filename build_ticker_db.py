import requests
import json
import sqlite3
import re
import zipfile
import io
import csv
import os
import logging
import time

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("build_ticker_db")

DB_FILE = os.environ.get('DB_FILE', os.path.join(os.path.dirname(os.path.abspath(__file__)), "tickers.db"))
USER_AGENT = f"ticker2cusip {os.environ.get('SEC_API_USER_EMAIL', 'your-email@example.com')}"

def get_company_tickers():
    logger.info(f"Fetching company_tickers.json from SEC... using User-Agent: {USER_AGENT}")
    headers = {"User-Agent": USER_AGENT}
    time.sleep(0.15) # Rate limiting safety
    resp = requests.get("https://www.sec.gov/files/company_tickers.json", headers=headers)
    resp.raise_for_status()
    data = resp.json()
    
    tickers = []
    for key, item in data.items():
        tickers.append({
            'cik': item['cik_str'],
            'ticker': item['ticker'],
            'name': item['title']
        })
    logger.info(f"Successfully found {len(tickers)} companies in company_tickers.json")
    return tickers

def get_latest_ftd_cusips(last_processed_url=None):
    logger.info("Checking for the latest Fails-to-Deliver file from SEC...")
    headers = {"User-Agent": USER_AGENT}
    
    index_url = "https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data"
    time.sleep(0.15) # Rate limiting safety
    resp = requests.get(index_url, headers=headers)
    resp.raise_for_status()
    
    match = re.search(r'href="([^"]*fails[^"]*\.zip)"', resp.text, re.IGNORECASE)
    if not match:
        logger.warning("Could not find the zip file link on the Fails to Deliver page.")
        return {}, None
    
    zip_path = match.group(1)
    if not zip_path.startswith("http"):
        zip_url = "https://www.sec.gov" + zip_path
    else:
        zip_url = zip_path
        
    if last_processed_url == zip_url:
        logger.info(f"Already processed latest FTD file: {zip_url}. Skipping download.")
        return {}, zip_url
        
    logger.info(f"Downloading FTD file target: {zip_url}")
    time.sleep(0.15) # Rate limiting safety
    zip_resp = requests.get(zip_url, headers=headers)
    zip_resp.raise_for_status()
    logger.info("FTD file downloaded successfully. Parsing CUSIPs...")
    
    cusip_map = {}
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as z:
        filename = z.namelist()[0]
        logger.info(f"Extracting subfile: {filename}")
        with z.open(filename) as f:
            content = f.read().decode('utf-8', errors='ignore')
            reader = csv.DictReader(content.splitlines(), delimiter='|')
            lines_processed = 0
            for row in reader:
                lines_processed += 1
                if not row or not row.get('SYMBOL'): continue
                symbol = row.get('SYMBOL', '').strip()
                cusip = row.get('CUSIP', '').strip()
                
                if symbol and cusip:
                    cusip_map[symbol] = cusip

    logger.info(f"Scanned {lines_processed} lines. Extracted CUSIPs for {len(cusip_map)} distinct symbols from the FTD file.")
    return cusip_map, zip_url

def build_db():
    logger.info(f"Starting Ticker DB Build Process against {DB_FILE}")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    logger.info("Setting up database schema...")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS companies (
            ticker TEXT PRIMARY KEY,
            cik INTEGER,
            name TEXT,
            cusip TEXT,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # We will FORCE refresh from scratch as requested, clearing table contents to emulate rebuild but keep schema
    logger.info("User requested full refresh. Clearing 'companies' and 'metadata'...")
    cursor.execute("DELETE FROM companies")
    cursor.execute("DELETE FROM metadata")
    
    tickers_list = get_company_tickers()
    cusip_map, new_zip_url = get_latest_ftd_cusips(last_processed_url=None)
    
    logger.info("Upserting combined Ticker/CUSIP data into database...")
    
    inserted_tickers = set()
    total_processed = 0
    
    for item in tickers_list:
        ticker = item['ticker']
        cusip = cusip_map.get(ticker, None)
        
        if cusip:
            cursor.execute("""
                INSERT INTO companies (ticker, cik, name, cusip, last_updated)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(ticker) DO UPDATE SET 
                    cik=excluded.cik, 
                    name=excluded.name, 
                    cusip=excluded.cusip,
                    last_updated=CURRENT_TIMESTAMP
            """, (ticker, item['cik'], item['name'], cusip))
        else:
            cursor.execute("""
                INSERT INTO companies (ticker, cik, name, cusip, last_updated)
                VALUES (?, ?, ?, NULL, CURRENT_TIMESTAMP)
                ON CONFLICT(ticker) DO UPDATE SET 
                    cik=excluded.cik, 
                    name=excluded.name, 
                    cusip=COALESCE(companies.cusip, excluded.cusip),
                    last_updated=CURRENT_TIMESTAMP
            """, (ticker, item['cik'], item['name']))
            
        inserted_tickers.add(ticker)
        total_processed += 1
        if total_processed % 3000 == 0:
            logger.info(f"  Progress: Inserted {total_processed} items...")
            
    if cusip_map:
        orphan_count = 0
        for symbol, cusip in cusip_map.items():
            if symbol not in inserted_tickers:
                cursor.execute("""
                    INSERT INTO companies (ticker, cik, name, cusip, last_updated)
                    VALUES (?, NULL, NULL, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(ticker) DO UPDATE SET 
                        cusip=excluded.cusip,
                        last_updated=CURRENT_TIMESTAMP
                """, (symbol, cusip))
                orphan_count += 1
        logger.info(f"Inserted {orphan_count} supplementary unstructured symbols from FTD.")
    
    if new_zip_url:
        cursor.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('last_ftd_url', ?)", (new_zip_url,))
        
    conn.commit()
    conn.close()
    logger.info("Database update natively completed!")

if __name__ == "__main__":
    build_db()
