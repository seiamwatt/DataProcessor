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
from urllib.parse import urlparse, unquote
from rich.console import Console
import sys, os
from rich.progress import Progress
import threading
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# import rate limiter (inside the dataprocessor package so it ships with the install)
from dataprocessor.util.rate_limiter import rate_limiter

# one limiter shared by the API call and the PDF download: at most 200 requests per minute
rate_limiter = rate_limiter(window_size=60,max_request=200)
RETRY_COOLDOWN = 30      # seconds to pause every thread after a 429

PRO_PUBLICA_URL = "https://projects.propublica.org/nonprofits/api/v2"
IRS_PDF_URL = "https://apps.irs.gov/pub/epostcard/cor"

HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
OCR_WORKERS = int(5)
OCR_SLOTS = threading.BoundedSemaphore(OCR_WORKERS)
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

BLOCKED_DOMAINS = {"irs.gov", "propublica.org", "adobe.com", "intuit.com", "form990.org"}

NO_DOMAIN_VALUES = {"n/a", "na", "none", "nla", "nia", "not applicable", "same"}

# form 990 page 1 line J
WEBSITE_LABEL = re.compile(r"web\s*site\s*[:;.]?", re.IGNORECASE)

# strict wants a clean break after the tld, loose picks up ocr glue like
# "WWW.CARNEGIEHALL.ORGH(a)" where the next form label runs into the domain
TLD = r"(?:org|com|net|edu|info|us|io|co|ca|uk)"
DOMAIN_STRICT = re.compile(r"(?:www\.)?[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)*\." + TLD + r"\b", re.IGNORECASE)
DOMAIN_LOOSE = re.compile(r"(?:www\.)?[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)*\." + TLD, re.IGNORECASE)

# away from line J the page is full of form numbers and addresses, only trust
# something that spells out www
WWW_STRICT = re.compile(r"www\.[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)*\." + TLD + r"\b", re.IGNORECASE)
WWW_LOOSE = re.compile(r"www\.[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)*\." + TLD, re.IGNORECASE)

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


def need_ocr(pdf_reader, max_pages, start_page=0):
    text = ""

    for page in range(start_page, min(max_pages, len(pdf_reader.pages))):
        text += pdf_reader.pages[page].extract_text() or ""

    return len(text.strip()) < 50

def IMG_to_pdf(pdf_reader, max_pages, start_page=0):

    writer = PyPDF2.PdfWriter()

    for page in range(start_page, min(max_pages, len(pdf_reader.pages))):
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
# reads pages start_page .. max_pages-1 (0-based), OCR-ing them if they are scans
def extract_text(file, max_pages=2, start_page=0):
    ocr_path = None
    try:
        pdf_reader = PyPDF2.PdfReader(file)
        extracted_text = ""
        pages = range(start_page, min(max_pages, len(pdf_reader.pages)))

        if need_ocr(pdf_reader, max_pages, start_page):
            ocr_path = IMG_to_pdf(pdf_reader, max_pages, start_page)
            pdf_reader = PyPDF2.PdfReader(ocr_path)
            # the OCR'd pdf only holds the pages we asked for
            pages = range(len(pdf_reader.pages))

        for page in pages:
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
        rate_limiter.acquire()
        response = requests.get(url,timeout=30,headers=HEADERS)
        if response.status_code == 429:
            rate_limiter.cooldown(RETRY_COOLDOWN)
        response.raise_for_status()
        response = response.json()
        return response

    except Exception as e:
        print(e)
        return None



# propublica serves its filing downloads behind a bot check (403 to a script),
# the irs hosts the same scans unprotected, so build the irs url from the file name
# in propublica's link: .../download-filing?path=a/b/202301234567_990.pdf
def get_irs_pdf_url(pdf_url):
    if not pdf_url:
        return None

    try:
        query = urlparse(pdf_url).query

        # query can hold several params: "path=a/b/x.pdf&id=5"
        for param in query.split("&"):
            key, _, value = param.partition("=")   # partition splits on the first "=" only
            if key != "path":
                continue

            raw_path = unquote(value).split("/")   # unquote turns %2F back into /
            file_name = raw_path[-1]

            # legacy propublica scans (13-1923626_990_201006.pdf) are not on the irs mirror
            if not file_name or "-" in file_name:
                return None
            return f"{IRS_PDF_URL}/{file_name}"

        return None   # no path= param in the url
    except Exception as e:
        print(f"irs url build failed: {e}")
        return None


def download_form990(pdf_url, retries=1):
    form990_url = get_irs_pdf_url(pdf_url)
    if not form990_url:
        print(f"no irs copy for {pdf_url}")
        return None

    for attempt in range(retries + 1):
        try:
            rate_limiter.acquire()
            response = requests.get(form990_url, timeout=60, headers=HEADERS)

            # rate limited: pause every thread, then try the same url again
            if response.status_code == 429:
                rate_limiter.cooldown(RETRY_COOLDOWN)
                continue

            response.raise_for_status()

            # the irs can answer 200 with an html error page
            if not response.content.startswith(b"%PDF"):
                print(f"not a pdf: {form990_url}")
                return None

            return BytesIO(response.content)
        except Exception as e:
            print(f"pdf download failed: {e}")
            return None

    print(f"still rate limited after {retries + 1} tries: {form990_url}")
    return None


FORM_TYPES = {0: "990", 1: "990-EZ", 2: "990-PF"}

# where to look for the Part III "Additional Data" page (0-based page numbers)
ADDITIONAL_DATA_FIRST_PAGE = 11
ADDITIONAL_DATA_LAST_PAGE = 31
ADDITIONAL_DATA_STEP = 4


def clean_text(text):
    text = re.sub(r"(\s*\.){3,}", " ", text)   # remove dot leaders ". . . ."
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def to_number(value):
    value = value.replace(",", "").strip()
    if value.isdigit():
        return int(value)
    return None


# Part I sits next to the rotated "Activities & Governance" margin label, which OCR
# turns into junk like "o ... 4 % 53" / "©"; drop tokens with no letters at either end
def strip_margin_noise(text):
    words = text.split()

    while words and (not re.search(r"[A-Za-z]", words[0]) or words[0] in ("o", "e")):
        words.pop(0)
    while words and not re.search(r"[A-Za-z]", words[-1]):
        words.pop()

    return " ".join(words)

# Part I line 1 and Part III line 1
def extract_mission_statement(text):
    mission_statement = {"part1": "", "part3": ""}

    part1 = re.search(r"most significant activities:?(.*?)2\s*Check this box", text, re.I | re.S)
    if part1:
        mission_statement["part1"] = strip_margin_noise(clean_text(part1.group(1)))

    part3 = re.search(r"Briefly describe the organization.s mission:(.*?)2\s*Did the organization undertake", text, re.I | re.S)
    if part3:
        mission_statement["part3"] = clean_text(part3.group(1))

    return mission_statement


# Part III lines 4a-4c, e.g.
# 4a (Code: ) (Expenses $ 1,234 including grants of $ 0 ) (Revenue $ 56 ) description...
# OCR adds noise: "4a = (Code:", "— including", and ")" read as "}"
def extract_program_services(text):
    program_services = []

    pattern = (
        r"4([abc])\W{0,4}\(Code:[^)]*\)\s*"
        r"\(Expenses\s*\$\s*([\d,]*)[^$]{0,10}?including grants of\s*\$\s*([\d,]*)\s*[)}]\s*"
        r"\(Revenue\s*\$\s*([\d,]*)\s*[)}]"
        r"(.*?)(?=4[bcde]\W{0,4}[(A-Z]|$)"
    )

    for program in re.finditer(pattern, text, re.I | re.S):
        program_services.append({
            "line": "4" + program.group(1),
            "expenses": to_number(program.group(2)),
            "grants": to_number(program.group(3)),
            "revenue": to_number(program.group(4)),
            "description": clean_text(re.sub(r"^\s*Description:", "", program.group(5))),
        })

    return program_services


# e-filed returns print "See Additional Data" on Part III and put the real text
# on an "Additional Data" page after the main form:
#   Form 990, Part III, Line 4a:
#   PUBLIC ART EXHIBITION SERVICES - ...
def extract_additional_data_programs(text):
    descriptions = {}

    pattern = r"Part III, Line (4[abc]):(.*?)(?=Form 990, Part III, Line|Additional Data|Software ID|Form 990 \(|$)"

    for match in re.finditer(pattern, text, re.I | re.S):
        descriptions[match.group(1).lower()] = clean_text(match.group(2))[:2000]

    return descriptions


# Part IV line 3 (political campaign) and line 4 (lobbying)
def extract_lobbying_indicators(text):
    lobbying_indicators = {"political_campaign": None, "lobbying": None}

    # each question runs from its own wording to the start of the next question;
    # the OCR'd Yes/No can land anywhere in that block ("...candidates No for public office?")
    questions = {
        "political_campaign": r"political campaign activities(.*?)(?:Section 501\(c\)\(3\) organizations|lobbying activities)",
        "lobbying": r"engage in lobbying activities(.*?)(?:Is the organization a section 501\(c\)\(4\)|\b5\s+Is the organization)",
    }

    for key, question in questions.items():
        match = re.search(question, text, re.I | re.S)
        if not match:
            continue

        # drop the 'If "Yes," complete Schedule C' instruction so its "Yes" is not read as the answer
        block = re.sub(r"If\W{0,3}Yes\W{0,4}complete", " ", match.group(1), flags=re.I)
        answer = re.search(r"\b(Yes|No)\b", block, re.I)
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


# 990 Part I line 5, e.g.
# 5 Total number of individuals employed in calendar year 2022 (Form W-3, box 1) . . . 5 123
# (older forms say "(Part V, line 2a)"); 990-EZ and 990-PF have no such line
def extract_employees(text, form_type):
    if form_type != "990":
        return None

    match = re.search(r"individuals employed in calendar year[^)]*\)(.*?)6\s*Total number of volunteers", text, re.I | re.S)
    if not match:
        return None

    numbers = re.findall(r"\d[\d,]*", clean_text(match.group(1)))[1:]   # first number is the line number
    if not numbers:
        return None
    return to_number(numbers[-1])


def clean_domain(domain):
    domain = domain.strip().strip(".").lower()
    domain = re.sub(r"^www\.", "", domain)

    if domain in BLOCKED_DOMAINS:
        return None

    # ocr turns form numbers and dollar amounts into things like "13.com"
    name = domain.split(".")[0]
    if len(name) < 2 or name.isdigit():
        return None

    return domain


# 990 page 1 line J "Website:"
def extract_domain(text):
    if not text:
        return None

    # ocr splits domains on the dots ("www. irs.gov"), close them up first
    text = re.sub(r"\s*\.\s*", ".", text)

    label = WEBSITE_LABEL.search(text)
    if label:
        # the value sits between line J and the H(a) block that follows it
        window = text[label.end():label.end() + 120]

        if window.strip().lower()[:15].strip(" :.") in NO_DOMAIN_VALUES:
            return None

        for pattern in (DOMAIN_STRICT, DOMAIN_LOOSE):
            match = pattern.search(window)
            if match:
                domain = clean_domain(match.group(0))
                if domain:
                    return domain

    # no usable line J (a 990-PF has no website field at all), fall back to a
    # spelled out www address anywhere in the text
    for pattern in (WWW_STRICT, WWW_LOOSE):
        for match in pattern.finditer(text):
            domain = clean_domain(match.group(0))
            if domain:
                return domain

    return None


# propublica gives the 501(c) subsection as a number (3 -> 501(c)(3));
# 92 is the irs code for 4947(a)(1) nonexempt charitable trusts
def format_subsection(code):
    if code in (None, "", 0):
        return None
    if code == 92:
        return "4947(a)(1)"
    return f"501(c)({code})"


def form990_field_extraction(text, form_type):
    text = text or ""

    mission_statement = extract_mission_statement(text)
    program_services = extract_program_services(text)
    lobbying_indicators = extract_lobbying_indicators(text)
    grants_paid = extract_grants_paid(text, form_type)
    year_of_formation = extract_year_of_formation(text)
    employees = extract_employees(text, form_type)
    domain = extract_domain(text)
    return {
        "domain": domain,
        "employees": employees,
        "mission_statement" : mission_statement,
        "program_services" : program_services,
        "lobbying_indicators" : lobbying_indicators,
        "grants_paid" : grants_paid,
        "year_of_formation": year_of_formation,
    }

def get_form990_fields(ein):
    try:
        response = propublica_connect(ein)
        if not response:
            print(f"{ein}: propublica lookup failed")
            return None

        organization = response["organization"]
        fillings = response.get("filings_with_data") or []
        if not fillings:
            print(f"{ein}: no filings with data")
            return None

        org_filling = fillings[0]
        form_type = FORM_TYPES.get(org_filling["formtype"])
        form990_url = org_filling["pdf_url"]

        form990 = download_form990(form990_url)
        if form990 is None:
            print(f"{ein}: could not download {form990_url}")
            return None

        # page 1 = Part I, page 2 = Part III, page 3 = Part IV
        extracted_text = extract_text(form990, max_pages=3)
        fields = form990_field_extraction(extracted_text, form_type)

        # program descriptions that only say "See Additional Data" are on a page after
        # the main form (12+ pages), OCR a few pages at a time until we find them
        if any("Additional Data" in program["description"] for program in fields["program_services"]):
            for start_page in range(ADDITIONAL_DATA_FIRST_PAGE, ADDITIONAL_DATA_LAST_PAGE, ADDITIONAL_DATA_STEP):
                more_text = extract_text(form990, max_pages=start_page + ADDITIONAL_DATA_STEP, start_page=start_page)
                descriptions = extract_additional_data_programs(more_text or "")
                for program in fields["program_services"]:
                    if program["line"] in descriptions:
                        program["description"] = descriptions[program["line"]]

                # stop once every line has its text (4c can spill onto the next page)
                if not any("Additional Data" in program["description"] for program in fields["program_services"]):
                    break
        fields["form_type"] = form_type
        fields["city"] = organization["city"]
        fields["state"] = organization["state"]
        fields["subsection"] = format_subsection(organization.get("subsection_code"))
        return fields

    except Exception as e: 
        print(e)
        return None
