import json
import logging
import os

import openai
from openai import OpenAI
# load openai submodules now, lazy loading from many threads at once deadlocks
import openai.resources
from dotenv import load_dotenv
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from dataprocessor.classification_module import system_prompt

load_dotenv()
GPT_KEY = os.getenv("GPT_key")
GPT_MODEL = "gpt-6-luna"

# columns of the input CSV that extract_fields reads
INPUT_COLS = [
    "name", "ein", "ntee_code", "subsection", "form_type", "city", "state",
    "year_of_formation", "revenue", "grants_paid", "lobbying", "political_campaign",
    "mission_statement_part1", "mission_statement_part3", "program_services",
]

# keys the model returns, in the order of system_prompt.output_format()
OUTPUT_COLS = [
    "field_primary", "field_secondary", "function_primary", "function_secondary",
    "mode", "patronage_focus", "audience", "identity_basis", "identity_group",
    "scope", "network_affiliate", "network_name", "supporting_org",
    "insufficient_text", "confidence_field", "confidence_function",
    "evidence_field", "evidence_function",
]


def extract_fields(row):
    name = row["name"]
    ein = row["ein"]
    ntee_code = row["ntee_code"]
    subsection = row["subsection"]
    form_type = row["form_type"]
    city = row["city"]
    state = row["state"]
    year_of_formation = row["year_of_formation"]
    revenue = row["revenue"]
    grants_paid = row["grants_paid"]
    lobbying_indicator = row["lobbying"]
    political_campaign_indicator = row["political_campaign"]
    mission_statement_part1 = row["mission_statement_part1"]
    mission_statement_part3 = row["mission_statement_part3"]
    program_services = row["program_services"]

    return {
        "name" : name,
        "ein" : ein,
        "ntee_code" : ntee_code,
        "subsection" : subsection,
        "form_type" : form_type,
        "city" : city,
        "state" : state,
        "year_of_formation" : year_of_formation,
        "revenue" : revenue,
        "grants_paid" : grants_paid,
        "lobbying_indicator" : lobbying_indicator,
        "political_campaign_indicator" : political_campaign_indicator,
        "mission_statement_part1" : mission_statement_part1,
        "mission_statement_part3" : mission_statement_part3,
        "program_services" : program_services,
    }


# rate limits and server hiccups are retried; after the last try the error is raised
# to the caller. Other API errors (bad key, bad request) are raised straight away.
@retry(
    retry=retry_if_exception_type((
        openai.APIConnectionError,
        openai.RateLimitError,
        openai.InternalServerError,
    )),
    wait=wait_exponential(multiplier=2, min=5, max=120),
    stop=stop_after_attempt(6),
    reraise=True,
)
def connect_gpt(api_key, extracted_fields):
    """Returns the model's coding as a dict, or None if the reply was not valid JSON."""
    prompt = system_prompt.prompt(extracted_fields)
    client = OpenAI(api_key=api_key)
    response = client.chat.completions.create(
        model=GPT_MODEL,
        messages=[
            {"role": "user", "content": prompt},
        ],
        response_format={"type": "json_object"},   # forces the reply to be JSON text
    )
    text = response.choices[0].message.content    # str, e.g. '{"field_primary": "FLD06", ...}'
    try:
        return json.loads(text)                   # str -> dict
    except json.JSONDecodeError as e:
        logging.error(f"GPT returned invalid JSON: {e}")
        return None
