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
from concurrent.futures import ThreadPoolExecutor
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# import rate limiter
from util.rate_limiter import rate_limiter

rate_limiter = rate_limiter(window_size=60,max_request=200)

# Propublica URLS
PROPUBLICA_URL = "https://projects.propublica.org/nonprofits/api/v2"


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

def propublica_api_call(params,url):
    try:
        response = requests.get(url=f"{url}/search.json", params=params)
        data = response.json()
        organizations = data.get("organizations",[])
    except Exception as e:
        print(f"API call error: {e}")
        return


def filer_results(results):

    output = []
    extracted_count = 0 
    for org in results:
        org_revenue = org.get("revenue", " ")
        org_ein = org.get("ein", " ")
        if org_revenue < 1000000:
            continue

        propublica_detail_url = f"{PROPUBLICA_URL}/organizations/{org_ein}.json"

        response = requests.get(propublica_detail_url)
        data = response.json()

        extracted_count +=1

        org_object = data.get("organization", {})

        if org_revenue >= 1000000:
            output.append(
                "name": org_object.get("name"),
                "ein": ein,
                "ntee_code": ntee_code,
                "ruling_date": ruling_date,
                "address": org_object.get("address"),
                "city": org_object.get("city"),
                "state": org_object.get("state"),
                "revenue": org_object.get("revenue_amount"),
                "asset_amount": org_object.get("asset_amount"),
                "total_asset_end": org_object.get("totassetend"),
            )
    return output

def populate_data(num_pages,ntee_category_id,start_state_index,end_state_index):

    url ="https://projects.propublica.org/nonprofits/api/v2"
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

        for i in range(start_state_index,end_state_index):
            print(f"State Index: {i}")
            futures = []
            results = []

            with ThreadPoolExecutor(max_workers=20) as process:
                for i in range(start_state_index,end_state_index):
                    print(f"State Index: {i}")

                    for page in range(num_pages):
                        params = {
                            "ntee[id]": ntee_category_id,
                            "page": page,
                            "state[id]": states[i]
                        }

                        propublica_process = process.submit(propublica_api_call,params,url)
                        futures.append(propublica_process)

                    for future in futures:
                        results.extend(future)
                        progress.update(task1,advance=1)
                        
            console = Console()
            console.print(f"Found {len(results)} total orgs from search")

            with Progress() as progress:
                task1 = progress.add_task("[red]Filtering Data", total=len(results))
                results = filer_results(futures)
                progress.update(task1,advance=1)


            return results


        


                

            
