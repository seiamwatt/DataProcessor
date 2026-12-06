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
import re
import tempfile
import ocrmypdf
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse, parse_qs
from rich.console import Console
import sys, os
from rich.progress import Progress
import threading
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

PRO_PUBLICA_URL = "https://projects.propublica.org/nonprofits/api/v2"
IRS_PDF_URL = "https://apps.irs.gov/pub/epostcard/cor"


HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
OCR_WORKERS = int(5)
OCR_SLOTS = threading.BoundedSemaphore(OCR_WORKERS)
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

BLOCKED_DOMAINS = {"irs.gov", "propublica.org", "adobe.com", "intuit.com", "form990.org"}

NO_DOMAIN_VALUES = {"n/a", "na", "none", "nla", "nia", "not applicable", "same"}

def resource_path(relative_path):
    if hasattr(sys, '_MEIPASS'):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)

load_env()

# OCR helpers
def load_csv(file_path):
    try:
        file = pd.read_csv(file_path)
        return file
    
    except Exception as e:
        print("load csv failed")
        return None


def need_ocr(pdf_reader, max_pages):
    text = ""

    for page in range(min(max_pages, len(pdf_reader.pages))):
        text += pdf_reader.pages[page].extract_text() or ""

    return len(text.strip()) < 50

def IMG_to_pdf(pdf_reader, max_pages):

    writer = PyPDF2.PdfWriter()

    for page in range(min(max_pages, len(pdf_reader.pages))):
        writer.add_page(pdf_reader.pages[page])

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        writer.write(tmp)
        tmp_path = tmp.name

    output_path = tmp_path.replace(".pdf", "_ocr.pdf")

    # jobs=1 because the UI already runs a batch of these in parallel, letting
    # each one grab every core just thrashes

    try:
        with OCR_SLOTS:
            ocrmypdf.ocr(
                tmp_path,
                output_path,
                deskew=True,
                force_ocr=True,
                progress_bar=False,
                jobs = 1,
                output_type = "pdf",
                optimize=0
            )
    finally:
        os.remove(tmp_path)
   

    return output_path


# use this FUNC only to extract text
def extract_text(file, max_pages=2):
    ocr_path = None

    try:
        pdf_reader = PyPDF2.PdfReader(file)
        extracted_text = ""

        if need_ocr(pdf_reader, max_pages):
            ocr_path = IMG_to_pdf(pdf_reader, max_pages)
            pdf_reader = PyPDF2.PdfReader(ocr_path)

        for page in range(min(max_pages, len(pdf_reader.pages))):
            extracted_text += pdf_reader.pages[page].extract_text() or ""

        return extracted_text
    except Exception as e:
        print(f"extract text failed: {e}")
        return None
    finally:
        if ocr_path and os.path.exists(ocr_path):
            os.remove(ocr_path)

def propublica_connect(ein):
    try:
        url =  f"{PRO_PUBLICA_URL}/organizations/{ein}.json"
        response = requests.get(url,timeout=30,headers=HEADERS)
        response.raise_for_status()
        response = response.json()

        return response

    except Exception as e:
        print(e)
        return None


# TODO from the extracted text extract mission statement (Part I and Part III) and program-service descriptions with their expenses. This is a text, which we will use to code activity (in addition to NTEE).
# lobbying and political-campaign indicators (Part IV, lines 3–4)
# grants paid
# city and state
# form type (990, 990-EZ, 990-PF)
# year of formation
FORM_TYPES = {0: "990", 1: "990-EZ", 2: "990-PF"}


def clean_text(text):
    text = re.sub(r"(\s*\.){3,}", " ", text)   # remove dot leaders ". . . ."
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def to_number(value):
    value = value.replace(",", "").strip()
    if value.isdigit():
        return int(value)
    return None


# Part I line 1 and Part III line 1
def extract_mission_statement(text):
    mission_statement = {"part1": "", "part3": ""}

    part1 = re.search(r"most significant activities:?(.*?)2\s*Check this box", text, re.I | re.S)
    if part1:
        mission_statement["part1"] = clean_text(part1.group(1))

    part3 = re.search(r"Briefly describe the organization.s mission:(.*?)2\s*Did the organization undertake", text, re.I | re.S)
    if part3:
        mission_statement["part3"] = clean_text(part3.group(1))

    return mission_statement


# Part III lines 4a-4c, e.g.
# 4a (Code: ) (Expenses $ 1,234 including grants of $ 0 ) (Revenue $ 56 ) description...
def extract_program_services(text):
    program_services = []

    pattern = (
        r"4([abc])\s*\(Code:[^)]*\)\s*"
        r"\(Expenses\s*\$\s*([\d,]*)\s*including grants of\s*\$\s*([\d,]*)\s*\)\s*"
        r"\(Revenue\s*\$\s*([\d,]*)\s*\)"
        r"(.*?)(?=4[bcde]\s*[(A-Z])"
    )

    for program in re.finditer(pattern, text, re.I | re.S):
        program_services.append({
            "line": "4" + program.group(1),
            "expenses": to_number(program.group(2)),
            "grants": to_number(program.group(3)),
            "revenue": to_number(program.group(4)),
            "description": clean_text(program.group(5)),
        })

    return program_services


# Part IV line 3 (political campaign) and line 4 (lobbying)
def extract_lobbying_indicators(text):
    lobbying_indicators = {"political_campaign": None, "lobbying": None}

    questions = {
        "political_campaign": r"political campaign activities.*?Schedule C, Part I\b",
        "lobbying": r"engage in lobbying activities.*?Schedule C, Part II\b",
    }

    for key, question in questions.items():
        match = re.search(question, text, re.I | re.S)
        if not match:
            continue

        # the answer comes right after the question
        answer = re.search(r"\b(Yes|No)\b", text[match.end(): match.end() + 100], re.I)
        if answer:
            lobbying_indicators[key] = answer.group(1).capitalize()

    return lobbying_indicators


# 990 line 13, 990-EZ line 10, 990-PF line 25
def extract_grants_paid(text, form_type):
    if form_type == "990-PF":
        match = re.search(r"Contributions, gifts, grants paid(.*?)26\s*Total expenses", text, re.I | re.S)
    elif form_type == "990-EZ":
        match = re.search(r"Grants and similar amounts paid(.*?)11\s*Benefits paid", text, re.I | re.S)
    else:
        match = re.search(r"Grants and similar amounts paid(.*?)14\s*Benefits paid", text, re.I | re.S)

    if not match:
        return None

    line = re.sub(r"\([^)]*\)", " ", match.group(1))   # remove "(Part IX, column (A), lines 1-3)"
    numbers = re.findall(r"\d[\d,]*", line)[1:]       # first number is the line number
    if not numbers:
        return None

    # 990-PF: first column is the amount, 990 / 990-EZ: last column is current year
    if form_type == "990-PF":
        return to_number(numbers[0])
    return to_number(numbers[-1])


def extract_year_of_formation(text):
    match = re.search(r"Year of formation:?\s*(\d{4})", text, re.I)
    if match:
        return int(match.group(1))
    return None


def form990_field_extraction(text, form_type):
    text = text or ""

    mission_statement = extract_mission_statement(text)
    program_services = extract_program_services(text)
    lobbying_indicators = extract_lobbying_indicators(text)
    grants_paid = extract_grants_paid(text, form_type)
    year_of_formation = extract_year_of_formation(text)
    return {
        "mission_statement" : mission_statement,
        "program_services" : program_services,
        "lobbying_indicators" : lobbying_indicators,
        "grants_paid" : grants_paid,
        "year_of_formation": year_of_formation,
    }


def get_form990_fields(ein):
    try:
        response = propublica_connect(ein)
        organization = response["organization"]
        fillings = response["filings_with_data"]
        org_filling = fillings[0]
        form_type = FORM_TYPES.get(org_filling["formtype"])
        form990_url = org_filling["pdf_url"]

        form990 = requests.get(form990_url,headers=HEADERS,timeout=30)
        form990.raise_for_status()

        # page 1 = Part I, page 2 = Part III, page 3 = Part IV
        extracted_text = extract_text(BytesIO(form990.content), max_pages=3)
        fields = form990_field_extraction(extracted_text, form_type)
        fields["form_type"] = form_type
        fields["city"] = organization["city"]
        fields["state"] = organization["state"]
        return fields

    except Exception as e: 
        print(e)
        return None
