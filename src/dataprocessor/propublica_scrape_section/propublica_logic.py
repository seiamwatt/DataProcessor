import json
import argparse
import requests
import pandas as pd
from dotenv import load_dotenv
from dataprocessor.config import load_env
from tqdm import tqdm
import PyPDF2
from io import BytesIO
import time
import os
import tempfile
from rich.console import Console
import sys, os
from rich.progress import Progress
from concurrent.futures import ThreadPoolExecutor, as_completed
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
# util/ lives in src/, two levels up from this file
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))

# import rate limiter
from util.rate_limiter import rate_limiter

# one limiter shared by search and detail calls: at most 200 requests per minute
rate_limiter = rate_limiter(window_size=60,max_request=200)

# Propublica URLS
PROPUBLICA_URL = "https://projects.propublica.org/nonprofits/api/v2"

MIN_REVENUE = 1000000
MAX_WORKERS = 5          # 200 req/min ≈ 3 req/s; at ~0.3-1s per request a few threads are enough
MAX_ATTEMPTS = 3
RETRY_COOLDOWN = 30      # seconds to pause everyone after a 429 / error


def resource_path(relative_path):
    if hasattr(sys, '_MEIPASS'):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)

load_env()
def load_csv(file_path):
    try:
        file = pd.read_csv(file_path)
        return file

    except Exception as e:
        print("load csv failed")
        return None

def rate_limited_get(url,params=None):
    # returns parsed json, or None if every attempt failed
    for attempt in range(MAX_ATTEMPTS):
        rate_limiter.acquire()
        try:
            response = requests.get(url=url, params=params, timeout=30)
        except Exception as e:
            print(f"API call error: {e}")
            rate_limiter.cooldown(RETRY_COOLDOWN)
            continue

        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            pause = int(retry_after) if retry_after and retry_after.isdigit() else RETRY_COOLDOWN
            print(f"Rate limited by ProPublica, pausing {pause}s")
            rate_limiter.cooldown(pause)
            continue

        # 404 = no such page / org, not worth retrying
        if response.status_code != 200:
            return None

        try:
            return response.json()
        except ValueError:
            return None

    return None

def propublica_api_call(params,url):
    data = rate_limited_get(f"{url}/search.json",params)
    if not data:
        return []
    return data.get("organizations",[])

def org_detail_call(org):
    ein = org.get("ein")
    if not ein:
        return None
    data = rate_limited_get(f"{PROPUBLICA_URL}/organizations/{ein}.json")
    if not data:
        return None
    return data.get("organization",{})

def to_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

def filter_results(results):
    # search results have no revenue field, so every org needs a detail call
    output = []
    obtained_count = 0
    appended_count = 0

    with Progress() as progress:
        task1 = progress.add_task("[red]Filtering Data", total=len(results))

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {executor.submit(org_detail_call,org): org for org in results}

            for future in as_completed(futures):
                progress.update(task1,advance=1)
                org = futures[future]
                org_object = future.result()

                if not org_object:
                    continue

                obtained_count += 1
                progress.console.print(f"organisation data obtained | number obtained: {obtained_count}")

                revenue = to_number(org_object.get("revenue_amount"))
                if revenue is None or revenue < MIN_REVENUE:
                    continue

                output.append({
                    "name": org_object.get("name"),
                    "ein": org.get("ein"),
                    "ntee_code": org_object.get("ntee_code"),
                    "ruling_date": org_object.get("ruling_date"),
                    "address": org_object.get("address"),
                    "city": org_object.get("city"),
                    "state": org_object.get("state"),
                    "revenue": org_object.get("revenue_amount"),
                    "asset_amount": org_object.get("asset_amount"),
                    "total_asset_end": org_object.get("totassetend"),
                })
                appended_count += 1
                progress.console.print(f"[green]Data appended: {org_object.get('name')} | Appended: {appended_count}")

    return output

def populate_data(num_pages,ntee_catagory_id,start_state_index,end_state_index):

    url = PROPUBLICA_URL
    results = []

    states = [
    "AL","AK","AZ","AR","CA","CO","CT","DE","FL","GA",
    "HI","ID","IL","IN","IA","KS","KY","LA","ME","MD",
    "MA","MI","MN","MS","MO","MT","NE","NV","NH","NJ",
    "NM","NY","NC","ND","OH","OK","OR","PA","RI","SC",
    "SD","TN","TX","UT","VT","VA","WA","WV","WI","WY",
    "DC","AS","GU","MP","PR","VI","ZZ"]

    with Progress() as progress:
        task1 = progress.add_task("[red]Processing pages", total=num_pages * (end_state_index - start_state_index))

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            for i in range(start_state_index,end_state_index):
                print(f"State Index: {i}")
                futures = []

                for page in range(num_pages):
                    params = {
                        "ntee[id]": ntee_catagory_id,
                        "page": page,
                        "state[id]": states[i]
                    }
                    futures.append(executor.submit(propublica_api_call,params,url))

                # finish one state before starting the next, so "State Index" progress stays accurate
                for future in as_completed(futures):
                    results.extend(future.result())
                    progress.update(task1,advance=1)

    # the same org can come back on more than one page
    unique = {}
    for org in results:
        unique.setdefault(org.get("ein"),org)
    results = list(unique.values())

    console = Console()
    console.print(f"Found {len(results)} total orgs from search")

    return filter_results(results)
