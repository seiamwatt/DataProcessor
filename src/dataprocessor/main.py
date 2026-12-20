from rich.console import Console

from dataprocessor.filter_module import report_filter_llm
import time
import questionary
import subprocess
import os

# CUSTOM MODULES HERE
from dataprocessor.main_module import main_page
from dataprocessor.main_module import settings_page
from dataprocessor.filter_module import filter_page
from dataprocessor.filter_module import report_filter_llm
from dataprocessor.propublica_scrape_module import propublica_UI
from dataprocessor.propublica_domain_finder_module import domain_finder_UI
from dataprocessor.Spider_module import spider_UI
from dataprocessor.wayback_module import wayback_UI
# from dataprocessor.analysis_module import analysis_ui
from dataprocessor.links_checker_module import links_checker_UI
from dataprocessor.summary_module import summary_UI
from dataprocessor.analysis_v2_module import analysis_v2_ui
from dataprocessor.analysis_v2_vip import analysis_v2_ui as analysis_v2_vip_ui
from dataprocessor.adjudicator_deepseek_module import adjudicator_ui
from dataprocessor.api_selector import api_selector
from dataprocessor.propublica_form990_extractor import form990_extractor_ui
from dataprocessor.util.ocr_deps import ensure_ocr_deps
from dataprocessor.classification_module import classification_ui
# SETUP ---------------------------------------------------------------------------

console = Console(color_system="truecolor")
script_dir = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------------
# MAIN UI -------------------------------------------------------------------------
ANALYSIS_SECTION = "Analysis Section"
PROPUBLICA_SECTION = "Propublica Section"
SPIDER_SECTION = "Spider Section"
WAYBACK_SECTION = "Wayback Section"
CLASSIFICATION_SECTION = "Classification"


FILTER_PAGE = "Filter data"


# LLM_ANALYSIS_URL = "LLM Analysis - url"
# LLM_ANALYSIS_PDF = "LLM Analysis - pdf"
# LLM_ANALYSIS_URL_V2 = "LLM Analysis - url"
# LLM_ANALYSIS_PDF_V2 = "LLM Analysis - pdf"
LLM_ANALYSIS = "LLM Analysis"
PROPUBLICA_ORG_FINDER = "Probulica API ORG Finder"
PROPUBLICA_DOMAIN_FINDER = "Propublica domain finder"
PROPUBLICA_FORM990_EXTRACTOR = "Propublica form990 extractor"
SPIDER_V1 = "Spider v1"
SPIDER_V2 = "Spider v2"
LINK_CHECKER = "Link Checker"
SUMMARY = "Summary"
SETTINGS = "Settings"
LLM_ANALYSIS_V2 = "LLM Analysis V2"
LLM_ANALYSIS_V2_VIP = "LLM Analysis V2 VIP"
ADJUDICATOR = "Adjudicator"
API_SELECTOR = "API Selector"
CLASSIFICATION_V1 = "Classification V1"


def main():
    ensure_ocr_deps(console)
    main_page.show()
    choice = questionary.select("Select terminal", choices = [FILTER_PAGE,ANALYSIS_SECTION,PROPUBLICA_SECTION,SPIDER_SECTION,WAYBACK_SECTION,LINK_CHECKER,ADJUDICATOR,CLASSIFICATION_SECTION,SUMMARY,API_SELECTOR,SETTINGS]).ask()
    
    if choice == FILTER_PAGE:
        filter_page.show()
    elif choice == ANALYSIS_SECTION:
        choice = questionary.select("Select version", choices = [LLM_ANALYSIS,LLM_ANALYSIS_V2,LLM_ANALYSIS_V2_VIP]).ask()
        if choice == LLM_ANALYSIS:
            analysis_ui.show()
        elif choice == LLM_ANALYSIS_V2:
            analysis_v2_ui.show()
        elif choice == LLM_ANALYSIS_V2_VIP:
            analysis_v2_vip_ui.show()
    elif choice == PROPUBLICA_SECTION:
        choice = questionary.select("Select tool", choices= [PROPUBLICA_ORG_FINDER,PROPUBLICA_DOMAIN_FINDER,PROPUBLICA_FORM990_EXTRACTOR]).ask()
        if choice == PROPUBLICA_ORG_FINDER:
            propublica_UI.show()
        elif choice == PROPUBLICA_FORM990_EXTRACTOR:
            form990_extractor_ui.show()
        elif choice == PROPUBLICA_DOMAIN_FINDER:
            domain_finder_UI.show()
    elif choice == SPIDER_SECTION:
        choice = questionary.select("Select version", choices = [SPIDER_V1,SPIDER_V2]).ask()
        if choice == SPIDER_V1:
            spider_UI.show()
        elif choice == SPIDER_V2:
            pass
    elif choice == WAYBACK_SECTION:
        wayback_UI.show()
    elif choice == LINK_CHECKER:
        links_checker_UI.show()
    elif choice == ADJUDICATOR:
        adjudicator_ui.show()
    elif choice == CLASSIFICATION_SECTION:
        classification_ui.show()
    elif choice == SUMMARY:
        summary_UI.show()
    elif choice == API_SELECTOR:
        api_selector.show()
    elif choice == SETTINGS:
        settings_page.show()
    

if __name__ == "__main__":
    main()
# ---------------------------------------------------------------------------------
# run locally:            uv run dataprocessor
# run GUI locally:        uv run dataprocessor-gui
# install as a CLI tool:  uv tool install git+https://github.com/seiamwatt/DataProcessor
#                         (installs both `dataprocessor` and `dataprocessor-gui`)
# launch installed GUI:   dataprocessor-gui
# upgrade installed tool: uv tool upgrade dataprocessor  (upgrades both)
# API keys go in ~/.dataprocessor/.env (or a .env in the working directory)

