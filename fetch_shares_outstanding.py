import requests
import json
import sqlite3
import zipfile
import io
import os
import time
import argparse
import logging
from datetime import datetime

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("fetch_shares")

DB_FILE = os.environ.get('DB_FILE', os.path.join(os.path.dirname(os.path.abspath(__file__)), "tickers.db"))
USER_AGENT = f"ticker2cusip {os.environ.get('SEC_API_USER_EMAIL', 'your-email@example.com')}"
BULK_ZIP_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"

def setup_db(force_refresh=False):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    if force_refresh:
        logger.info("Dropping existing shares_outstanding table to begin fresh ingest.")
        cursor.execute("DROP TABLE IF EXISTS shares_outstanding")
        
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS shares_outstanding (
            cik INTEGER,
            end_date TEXT,
            filed_date TEXT,
            shares INTEGER,
            tag TEXT,
            share_class TEXT,
            source_form TEXT,
            PRIMARY KEY (cik, end_date, tag, share_class)
        )
    """)
    conn.commit()
    conn.close()

def get_cik_list():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT cik FROM companies WHERE cik IS NOT NULL")
    ciks = [row[0] for row in cursor.fetchall()]
    conn.close()
    return ciks

def extract_shares_from_facts(facts_json, cik):
    records = {}
    facts = facts_json.get("facts", {})
    
    # Check for multi-class structure in the primary cover page tag
    dei_shares_facts = facts.get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
    
    # Analyze if multiple distinct segments (classes) exist for the same filing date
    classes_per_filing = {}
    for dp in dei_shares_facts:
        filed = dp.get("filed")
        if not filed: continue
        # Use segment as a proxy for share class
        seg = str(dp.get("segment", "none"))
        if filed not in classes_per_filing:
            classes_per_filing[filed] = set()
        classes_per_filing[filed].add(seg)
    
    is_multi_class = any(len(classes) > 1 for classes in classes_per_filing.values())
    if is_multi_class:
        logger.info(f"CIK {cik}: Multi-class capital structure detected. Prioritizing 10-Q/10-K filings.")
    
    target_tags = [
        ("dei", "EntityCommonStockSharesOutstanding"),
        ("us-gaap", "CommonStockSharesOutstanding"),
        ("us-gaap", "PreferredStockSharesOutstanding")
    ]
    
    for taxonomy, tag in target_tags:
        if taxonomy in facts and tag in facts[taxonomy]:
            units = facts[taxonomy][tag].get("units", {})
            if "shares" in units:
                data_points = units["shares"]
                for dp in data_points:
                    end_date = dp.get("end")
                    filed_date = dp.get("filed")
                    val = dp.get("val")
                    form = dp.get("form")
                    
                    if not end_date or val is None:
                        continue
                        
                    # Basic date filtering to keep data manageable
                    if end_date < "2018-01-01":
                        continue
                        
                    # If multi-class, strictly prioritize periodic reports (10-Q/K)
                    # to avoid inconsistent snapshots from 8-Ks or other prospectus forms
                    if is_multi_class and form not in ["10-Q", "10-K"]:
                        continue
                        
                    share_class = "common"
                    if "segment" in dp:
                        for ax, mem in dp["segment"].items():
                            # Extract class name from XBRL members like "CommonClassAMember"
                            sc_mem = mem.split(':')[-1]
                            share_class = sc_mem.replace("Member", "").replace("Stock", "").replace("Common", "")
                            # Format for readability (e.g., "ClassA" -> "Class A")
                            share_class = re.sub(r'([a-z])([A-Z])', r'\1 \2', share_class).strip()

                    key = (end_date, tag, share_class)
                    
                    # If we have multiple entries for the same key, keep the one from the most recent filing date
                    if key in records:
                        if filed_date and records[key]['filed_date'] and filed_date > records[key]['filed_date']:
                             records[key] = {
                                 'cik': cik,
                                 'end_date': end_date,
                                 'filed_date': filed_date,
                                 'shares': val,
                                 'tag': tag,
                                 'share_class': share_class,
                                 'source_form': form
                             }
                    else:
                        records[key] = {
                             'cik': cik,
                             'end_date': end_date,
                             'filed_date': filed_date,
                             'shares': val,
                             'tag': tag,
                             'share_class': share_class,
                             'source_form': form
                        }
    
    return list(records.values())

def insert_records(records):
    if not records:
        return
        
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.executemany("""
        INSERT OR REPLACE INTO shares_outstanding (cik, end_date, filed_date, shares, tag, share_class, source_form)
        VALUES (:cik, :end_date, :filed_date, :shares, :tag, :share_class, :source_form)
    """, records)
    conn.commit()
    conn.close()

def bulk_load():
    setup_db(force_refresh=True)
    ciks = get_cik_list()
    valid_ciks = set(ciks)
    logger.info(f"Loaded {len(valid_ciks)} CIKs from Database mapping structure.")
    
    logger.info(f"Downloading bulk SEC facts dump (approx 1.3GB)... Using User-Agent: {USER_AGENT}")
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(BULK_ZIP_URL, headers=headers, stream=True)
    resp.raise_for_status()
    
    temp_zip_path = "/tmp/companyfacts.zip"
    if not os.path.exists(temp_zip_path):
        logger.info("Initializing massive disk-write to cache zip object. Holding thread...")
        with open(temp_zip_path, 'wb') as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
    else:
        logger.info("Found existing payload in tmp dir! Using cache.")
                
    count = 0
    batch_records = []
    
    logger.info("Processing zip archive linearly...")
    with zipfile.ZipFile(temp_zip_path) as z:
        file_list = z.namelist()
        logger.info(f"Archive Contains {len(file_list)} JSON blobs...")
        
        for filename in file_list:
            if not filename.endswith('.json'): continue
            
            try:
                cik_str = filename.replace('CIK', '').replace('.json', '')
                cik = int(cik_str)
            except ValueError:
                continue
                
            if cik not in valid_ciks:
                continue
                
            with z.open(filename) as f:
                content = f.read().decode('utf-8')
                try:
                    data = json.loads(content)
                except json.JSONDecodeError:
                    continue
            
            extracted = extract_shares_from_facts(data, cik)
            batch_records.extend(extracted)
            
            count += 1
            if count % 1000 == 0:
                logger.info(f"  Processed {count}/{len(file_list)} files... Inserting {len(batch_records)} active timelines to DB.")
                insert_records(batch_records)
                batch_records = []
                
    if batch_records:
        insert_records(batch_records)
        
    logger.info(f"Bulk Process Finished. Analyzed {count} exact CIK matches!")

def incremental_load():
    setup_db(force_refresh=False)
    ciks = get_cik_list()
    logger.info(f"Starting incremental payload sequence for {len(ciks)} CIKs via API...")
    logger.info(f"Using SEC Compliance Data Agent String: {USER_AGENT}")
    
    headers = {"User-Agent": USER_AGENT}
    
    count = 0
    batch_records = []
    
    for cik in ciks:
        cik_padded = str(cik).zfill(10)
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_padded}.json"
        
        try:
            resp = requests.get(url, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                extracted = extract_shares_from_facts(data, cik)
                batch_records.extend(extracted)
            elif resp.status_code == 404:
                pass
            elif resp.status_code == 429:
                logger.warning(f"RATE LIMIT RECIEVED on: {url} -- Sleeping for 4 seconds!")
                time.sleep(4)
            else:
                logger.error(f"Failed to fetch {url}: {resp.status_code}")
        except Exception as e:
            logger.error(f"Error fetching {url}: {e}")
            
        count += 1
        
        # SEC Limit: Strictly 10 Req per sec. Setting it to exactly 0.12 ensures absolute compliance (max ~8.3 rps)
        time.sleep(0.12)
        
        if count % 100 == 0:
            logger.info(f"  Pacing: {count}/{len(ciks)} parsed... Uploading {len(batch_records)} points to DB natively.")
            insert_records(batch_records)
            batch_records = []
            
    if batch_records:
        insert_records(batch_records)
        
    logger.info(f"Incremental update complete spanning {count} entities.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch SEC Shares Outstanding Time-Series")
    parser.add_argument("--mode", choices=['bulk', 'incremental'], required=True, 
                        help="Mode: 'bulk' downloads 1.3GB dump once. 'incremental' queries individual tickers via API.")
    args = parser.parse_args()
    
    if args.mode == 'bulk':
        bulk_load()
    else:
        incremental_load()
