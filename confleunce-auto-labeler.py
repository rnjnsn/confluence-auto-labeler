"""
Confluence Intelligent Auto-Labeling System

A Python script that automatically extracts and applies hierarchical labels to 
Confluence pages based on title patterns and parent page inheritance. Processes 
recent pages and maintains consistent taxonomy across the knowledge base.

Author: René Jensen
License: MIT
"""

import requests
from requests.auth import HTTPBasicAuth
import re
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from dateutil import parser
import os

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('confluence_labeler.log'),
        logging.StreamHandler()
    ]
)

# Configuration - Set these as environment variables or update directly
EMAIL = os.getenv("CONFLUENCE_EMAIL", "your.email@company.com")
API_TOKEN = os.getenv("CONFLUENCE_API_TOKEN", "your_api_token_here")
BASE_URL = os.getenv("CONFLUENCE_BASE_URL", "https://confluence.company.com")

# Processing configuration
SPACE_KEY = "YOUR_SPACE"  # Confluence space key to process
DAYS_BACK = 7  # Number of days to look back for recent pages

# Common words to exclude from individual labels
STOP_WORDS = {'and', 'or', 'the', 'in', 'on', 'at', 'to', 'for', 'of', 'with'}

# Setup authentication
auth = HTTPBasicAuth(EMAIL, API_TOKEN)
headers = {"Accept": "application/json", "Content-Type": "application/json"}


def fetch_all_pages(space_key):
    """
    Fetches all pages from a specified Confluence space with pagination support.
    
    Args:
        space_key (str): The key of the Confluence space
        
    Returns:
        list: All pages in the space with ancestors and history
    """
    all_pages = []
    url = f"{BASE_URL}/rest/api/content?spaceKey={space_key}&type=page&limit=100&expand=ancestors,history"
   
    while url:
        logging.info(f"Fetching pages batch from: {url}")
        response = requests.get(url, headers=headers, auth=auth)
       
        if response.status_code != 200:
            logging.error(f"Failed to retrieve pages: {response.status_code}")
            break

        data = response.json()
        pages = data.get("results", [])
        all_pages.extend(pages)

        url = data.get("_links", {}).get("next")
        if url:
            url = f"{BASE_URL}{url}"

        logging.info(f"Total pages collected: {len(all_pages)}")

    return all_pages


def filter_recent_pages(all_pages, days):
    """
    Filters pages created within the specified number of days.
    
    Args:
        all_pages (list): All pages to filter
        days (int): Number of days to look back
        
    Returns:
        list: Pages created within the specified timeframe
    """
    recent_pages = []
    cutoff_date = datetime.now(timezone.utc) - timedelta(days=days)
    logging.info(f"Cutoff date: {cutoff_date.isoformat()}")

    for page in all_pages:
        try:
            created_date = parser.parse(page["history"]["createdDate"]).astimezone(timezone.utc)
           
            if created_date >= cutoff_date:
                ancestors = page.get("ancestors", [])
                ancestor_ids = [ancestor["id"] for ancestor in ancestors]
               
                recent_pages.append({
                    'id': page['id'],
                    'title': page['title'],
                    'created': created_date,
                    'ancestor_ids': ancestor_ids
                })
                logging.info(f"Page will be processed: '{page['title']}' (Created: {created_date.isoformat()})")
            else:
                logging.debug(f"Page skipped: '{page['title']}' (Created: {created_date.isoformat()})")
               
        except (KeyError, ValueError) as e:
            logging.error(f"Error processing page {page.get('id', 'unknown')}: {str(e)}")

    logging.info(f"Found {len(recent_pages)} recent pages to process")
    return recent_pages


def extract_labels(title):
    """
    Extracts labels from page title using pattern matching.
    
    The function looks for patterns like "Label — Title" and extracts:
    - The complete label (with spaces replaced by underscores)
    - Individual words from the label (excluding stop words)
    
    Special cases:
    - [Archived] becomes "archive"
    
    Args:
        title (str): The page title to extract labels from
        
    Returns:
        list: Extracted labels
    """
    logging.info(f"Processing title: '{title}'")
    matches = re.findall(r'^(\S+)\s+—\s+', title)
    all_labels = set()  # Using a set to avoid duplicates
   
    for match in matches:
        # Special case for [Archived]
        if match.strip().lower() == "archived":
            all_labels.add("archive")
            continue
           
        # Add the complete label (words joined with underscore)
        complete_label = match.strip().lower().replace(" - ", "_").replace(" ", "_")
        all_labels.add(complete_label)
       
        # Add individual words as separate labels, excluding stop words and hyphens
        words = match.strip().lower().replace(" - ", " ").split()
        for word in words:
            if word not in STOP_WORDS and word != "-":
                all_labels.add(word)

    if all_labels:
        logging.info(f"Found labels: {all_labels}")
    else:
        logging.info("No labels found")
        return []

    return list(all_labels)


def build_page_hierarchy(pages):
    """
    Builds hierarchical label structure by propagating parent labels to children.
    
    Creates a mapping where each page has:
    - direct_labels: Labels extracted from its own title
    - inherited_labels: Labels from all ancestor pages
    
    Args:
        pages (list): Pages to process
        
    Returns:
        dict: Mapping of page IDs to their label information
    """
    # Create a mapping of page IDs to their direct labels and initialize inherited labels
    page_labels = {}
    for page in pages:
        page_labels[page['id']] = {
            'direct_labels': extract_labels(page['title']),
            'inherited_labels': set(),
            'ancestor_ids': page['ancestor_ids']
        }
   
    # Propagate labels down the hierarchy
    for page_id, page_info in page_labels.items():
        # For each ancestor of the current page
        for ancestor_id in page_info['ancestor_ids']:
            if ancestor_id in page_labels:
                # Add the ancestor's direct labels to the current page's inherited labels
                page_info['inherited_labels'].update(page_labels[ancestor_id]['direct_labels'])
   
    return page_labels


def add_labels(page_id, direct_labels, inherited_labels):
    """
    Adds labels to a Confluence page, avoiding duplicates.
    
    Args:
        page_id (str): The ID of the page to label
        direct_labels (list): Labels extracted from the page's own title
        inherited_labels (set): Labels inherited from parent pages
    """
    all_labels = set(direct_labels) | set(inherited_labels)
    if not all_labels:
        return

    url = f"{BASE_URL}/rest/api/content/{page_id}/label"
   
    try:
        response = requests.get(url, headers=headers, auth=auth)
        response.raise_for_status()
        existing_labels = {label["name"] for label in response.json()["results"]}
        new_labels = [label for label in all_labels if label not in existing_labels]
       
        if new_labels:
            label_data = [{"prefix": "global", "name": label} for label in new_labels]
            response = requests.post(url, headers=headers, json=label_data, auth=auth)
            response.raise_for_status()
            logging.info(f"Added labels {new_labels} to page {page_id}")
        else:
            logging.info(f"No new labels to add for page {page_id}")
           
    except requests.exceptions.RequestException as e:
        logging.error(f"Failed to process labels for page {page_id}: {str(e)}")


def main():
    """Main execution function."""
    logging.info(f"Starting label update for space {SPACE_KEY}")
    logging.info(f"Processing pages created or modified in the last {DAYS_BACK} days")
   
    all_pages = fetch_all_pages(SPACE_KEY)
    recent_pages = filter_recent_pages(all_pages, DAYS_BACK)
   
    # Build the page hierarchy and compute all labels
    page_labels = build_page_hierarchy(recent_pages)
   
    # Apply labels to each page
    for page_id, label_info in page_labels.items():
        add_labels(
            page_id,
            label_info['direct_labels'],
            label_info['inherited_labels']
        )

    logging.info("Label update completed")


if __name__ == "__main__":
    main()
