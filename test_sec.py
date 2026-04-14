import requests
import json
headers = {'User-Agent': 'TestApp test@example.com'}
r = requests.get('https://www.sec.gov/files/company_tickers.json', headers=headers)
data = r.json()
print("company_tickers keys:", list(data.keys())[:5])
print("First item:", data['0'])

r2 = requests.get('https://www.sec.gov/files/company_tickers_exchange.json', headers=headers)
data2 = r2.json()
print("\ncompany_tickers_exchange keys:", data2.keys())
print("exchange fields:", data2['fields'])
print("exchange first item:", data2['data'][0])

