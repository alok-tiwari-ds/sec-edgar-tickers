import requests
import json

headers = {"User-Agent": "ticker2cusip test@example.com"}
r = requests.get("https://data.sec.gov/submissions/CIK0001652044.json", headers=headers)
data = r.json()

recent = data.get("filings", {}).get("recent", {})
accessions = recent.get("accessionNumber", [])
forms = recent.get("form", [])

for acc, frm in zip(accessions[:20], forms[:20]):
    print(f"{frm}: {acc}")
