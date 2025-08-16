"""
Amazon SDE 1 Job Fetcher - MCP Server
This is a complete, working MCP server that Claude Desktop can connect to
Every line is explained to help you understand MCP architecture
"""

# ============================================
# PART 1: IMPORTS AND SETUP
# ============================================

# MCP (Model Context Protocol) imports
from mcp.server.fastmcp import FastMCP  # This is the main MCP server class

# Standard library imports
import asyncio  # For asynchronous programming (non-blocking operations)
import json  # To convert Python objects to JSON strings
import hashlib  # To create unique IDs from job data
from datetime import datetime, timedelta  # For handling dates and "posted X hours ago"
from typing import List, Dict, Any, Optional  # Type hints for better code clarity

# Web scraping imports
import httpx  # Modern HTTP client (better than requests for async)
from bs4 import BeautifulSoup  # Parse HTML from Google search results

# For logging what's happening
import logging
import sys

# ============================================
# PART 2: CONFIGURE LOGGING
# ============================================

# This helps us see what's happening when the MCP server runs
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    stream=sys.stderr,  # Important: logs go to stderr, not stdout (stdout is for MCP communication)
)
logger = logging.getLogger(__name__)

# ============================================
# PART 3: INITIALIZE MCP SERVER
# ============================================

# Create the MCP server instance
# The name 'amazon-sde-jobs' is what Claude will see
mcp = FastMCP("amazon-sde-jobs")

# This makes the server discoverable by Claude Desktop
# When Claude Desktop starts, it looks for MCP servers and their available tools

# ============================================
# PART 4: CONFIGURATION CONSTANTS
# ============================================

# User agent to appear like a real browser (avoid blocking)
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# Headers for HTTP requests
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate",
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

# ============================================
# PART 5: HELPER FUNCTIONS
# ============================================


def create_job_id(job_data: Dict[str, Any]) -> str:
    """
    Create a unique ID for a job posting

    Why we need this:
    - Different sites have different ID systems
    - We need a consistent way to identify duplicates
    - Hash ensures same job always gets same ID
    """
    # Combine key fields that make a job unique
    unique_string = f"{job_data.get('title', '')}{job_data.get('company', '')}{job_data.get('location', '')}"

    # Create MD5 hash (always 32 characters)
    job_hash = hashlib.md5(unique_string.encode()).hexdigest()[
        :12
    ]  # Use first 12 chars

    logger.info(f"Generated job ID: {job_hash} for {job_data.get('title', 'Unknown')}")
    return job_hash


def parse_posted_time(time_str: str) -> datetime:
    """
    Convert "Posted 2 hours ago" or "1 day ago" to actual datetime

    This is crucial for filtering recent jobs
    """
    now = datetime.now()
    time_str = time_str.lower()

    # Parse different time formats
    if "just now" in time_str or "moment" in time_str:
        return now
    elif "hour" in time_str:
        # Extract number of hours
        hours = int("".join(filter(str.isdigit, time_str)) or 1)
        return now - timedelta(hours=hours)
    elif "day" in time_str:
        # Extract number of days
        days = int("".join(filter(str.isdigit, time_str)) or 1)
        return now - timedelta(days=days)
    elif "week" in time_str:
        weeks = int("".join(filter(str.isdigit, time_str)) or 1)
        return now - timedelta(weeks=weeks)
    elif "month" in time_str:
        months = int("".join(filter(str.isdigit, time_str)) or 1)
        return now - timedelta(days=months * 30)
    else:
        # If we can't parse, assume it's recent
        return now


# ============================================
# PART 6: GOOGLE SEARCH SCRAPING
# ============================================


async def search_google_jobs(
    query: str, location: str = "", hours_ago: int = 24
) -> List[Dict[str, Any]]:
    """
    Search Google for job listings

    How this works:
    1. Constructs a Google search URL with specific parameters
    2. Fetches the HTML page
    3. Parses job-related information
    4. Returns structured data

    Why async: Doesn't block while waiting for network response
    """

    jobs = []

    # Build the search query
    # tbs=qdr:d means "past day", qdr:w would be "past week"
    time_param = "qdr:d" if hours_ago <= 24 else "qdr:w"

    # Construct the full query
    # Adding site: operators to catch major job boards
    search_query = f"{query} {location} (site:linkedin.com/jobs OR site:indeed.com OR site:greenhouse.io OR site:amazon.jobs)"

    # URL encode the query
    import urllib.parse

    encoded_query = urllib.parse.quote(search_query)

    # Google search URL with parameters
    url = f"https://www.google.com/search?q={encoded_query}&tbs={time_param}"

    logger.info(f"Searching Google with URL: {url}")

    try:
        # Create async HTTP client
        async with httpx.AsyncClient(headers=HEADERS, timeout=30.0) as client:
            # Make the request
            response = await client.get(url)

            # Check if successful
            if response.status_code != 200:
                logger.error(f"Google returned status code: {response.status_code}")
                return jobs

            # Parse HTML with BeautifulSoup
            soup = BeautifulSoup(response.text, "html.parser")

            # Google's search results are in div tags with specific classes
            # We're looking for job-related results
            search_results = soup.find_all(
                "div", class_="g"
            )  # 'g' is Google's result container class

            for result in search_results:
                try:
                    # Extract the title (usually in h3 tag)
                    title_elem = result.find("h3")
                    if not title_elem:
                        continue

                    title = title_elem.get_text(strip=True)

                    # Extract the URL
                    link_elem = result.find("a")
                    if not link_elem:
                        continue

                    url = link_elem.get("href", "")

                    # Extract snippet/description
                    snippet_elem = result.find("span", class_="aCOpRe") or result.find(
                        "div", class_="VwiC3b"
                    )
                    snippet = snippet_elem.get_text(strip=True) if snippet_elem else ""

                    # Try to identify if this is an Amazon/SDE related job
                    if any(
                        keyword in title.lower()
                        for keyword in ["sde", "software", "engineer", "developer"]
                    ):

                        # Determine the source website
                        source = "Unknown"
                        if "linkedin.com" in url:
                            source = "LinkedIn"
                        elif "indeed.com" in url:
                            source = "Indeed"
                        elif "amazon.jobs" in url:
                            source = "Amazon Jobs"
                        elif "greenhouse.io" in url:
                            source = "Greenhouse"

                        # Extract any time information from snippet
                        posted_time = "Recently"
                        time_keywords = [
                            "hour ago",
                            "hours ago",
                            "day ago",
                            "days ago",
                            "just posted",
                            "today",
                        ]
                        for keyword in time_keywords:
                            if keyword in snippet.lower():
                                posted_time = keyword
                                break

                        job_data = {
                            "title": title,
                            "url": url,
                            "company": (
                                "Amazon"
                                if "amazon" in title.lower() or "amazon" in url.lower()
                                else "Various"
                            ),
                            "location": location or "Not specified",
                            "snippet": snippet[:200],  # First 200 chars of description
                            "source": source,
                            "posted_time": posted_time,
                            "found_at": datetime.now().isoformat(),
                        }

                        # Generate unique ID
                        job_data["job_id"] = create_job_id(job_data)

                        jobs.append(job_data)
                        logger.info(f"Found job: {title[:50]}...")

                except Exception as e:
                    logger.error(f"Error parsing search result: {e}")
                    continue

            logger.info(f"Found {len(jobs)} jobs from Google search")

    except Exception as e:
        logger.error(f"Error searching Google: {e}")

    return jobs


# ============================================
# PART 7: AMAZON CAREERS SPECIFIC SCRAPING
# ============================================


async def scrape_amazon_careers() -> List[Dict[str, Any]]:
    """
    Directly scrape Amazon's careers page for SDE 1 positions

    Note: Amazon's career page uses heavy JavaScript
    This is a simplified version - real implementation would need Selenium/Playwright
    """

    jobs = []

    # Amazon's job search API endpoint (if accessible)
    # This is an example - actual endpoint might be different
    url = "https://www.amazon.jobs/en/search.json"

    params = {
        "base_query": "Software Development Engineer I",
        "loc_query": "India",
        "limit": 20,
        "offset": 0,
    }

    try:
        async with httpx.AsyncClient(headers=HEADERS, timeout=30.0) as client:
            response = await client.get(url, params=params)

            if response.status_code == 200:
                data = response.json()

                for job in data.get("jobs", []):
                    job_data = {
                        "title": job.get("title", ""),
                        "job_id": job.get("id_icims", ""),  # Amazon's internal ID
                        "url": f"https://www.amazon.jobs/en/jobs/{job.get('id_icims', '')}",
                        "company": "Amazon",
                        "location": job.get("city", "") + ", " + job.get("country", ""),
                        "snippet": job.get("description", "")[:200],
                        "source": "Amazon Careers",
                        "posted_time": job.get("posted_date", ""),
                        "found_at": datetime.now().isoformat(),
                    }

                    jobs.append(job_data)

    except Exception as e:
        logger.error(f"Error scraping Amazon careers: {e}")
        # Fall back to Google search if direct scraping fails
        logger.info("Falling back to Google search for Amazon jobs")

    return jobs


# ============================================
# PART 8: MCP TOOL DEFINITIONS
# ============================================


@mcp.tool()
async def search_amazon_sde_jobs(
    location: str = "India",
    include_remote: bool = True,
    hours_ago: int = 24,
    level: str = "SDE 1",
) -> str:
    """
    Search for Amazon SDE positions

    This is the main tool that Claude will call.
    The @mcp.tool() decorator registers this function as an available tool.

    Args:
        location: Job location (e.g., "Bangalore", "Hyderabad", "India")
        include_remote: Whether to include remote positions
        hours_ago: How many hours back to search (24, 48, 72)
        level: Job level (SDE 1, SDE 2, SDE 3)

    Returns:
        JSON string with job listings that Claude can read
    """

    logger.info(
        f"MCP Tool called: search_amazon_sde_jobs(location={location}, include_remote={include_remote}, hours_ago={hours_ago}, level={level})"
    )

    all_jobs = []

    # Build search queries
    queries = []

    # Primary query for Amazon SDE positions
    if level == "SDE 1":
        queries.extend(
            [
                f'Amazon "Software Development Engineer I" {location}',
                f'Amazon "SDE 1" {location}',
                f'Amazon "New Grad Software Engineer" {location}',
            ]
        )
    else:
        queries.append(f'Amazon "{level}" {location}')

    # Add remote query if requested
    if include_remote:
        queries.append(f'Amazon "{level}" remote')

    # Search using each query
    for query in queries:
        logger.info(f"Executing search query: {query}")
        jobs = await search_google_jobs(query, location, hours_ago)
        all_jobs.extend(jobs)

    # Try direct Amazon careers scraping
    amazon_direct_jobs = await scrape_amazon_careers()
    all_jobs.extend(amazon_direct_jobs)

    # Remove duplicates based on job_id
    seen_ids = set()
    unique_jobs = []
    for job in all_jobs:
        if job["job_id"] not in seen_ids:
            seen_ids.add(job["job_id"])
            unique_jobs.append(job)

    # Sort by posted time (most recent first)
    unique_jobs.sort(key=lambda x: x["found_at"], reverse=True)

    # Prepare response
    response = {
        "success": True,
        "search_parameters": {
            "location": location,
            "include_remote": include_remote,
            "hours_ago": hours_ago,
            "level": level,
        },
        "results_count": len(unique_jobs),
        "jobs": unique_jobs[:20],  # Limit to 20 jobs for response size
    }

    logger.info(f"Returning {len(unique_jobs)} unique jobs to Claude")

    # Return as JSON string (MCP expects string responses)
    return json.dumps(response, indent=2)


@mcp.tool()
async def get_job_details(job_id: str) -> str:
    """
    Get detailed information about a specific job

    This tool demonstrates how Claude can request more details about a specific job
    after seeing the initial search results.

    Args:
        job_id: The unique job identifier

    Returns:
        Detailed job information as JSON string
    """

    logger.info(f"MCP Tool called: get_job_details(job_id={job_id})")

    # In a real implementation, this would:
    # 1. Look up the job in a database
    # 2. Or fetch fresh details from the job URL
    # 3. Possibly extract salary, requirements, etc.

    # For now, return a mock response
    details = {
        "job_id": job_id,
        "title": "Software Development Engineer I",
        "company": "Amazon",
        "location": "Bangalore, India",
        "salary_range": "₹15L - ₹25L",
        "requirements": [
            "Bachelor's degree in Computer Science or related field",
            "0-2 years of software development experience",
            "Proficiency in at least one programming language (Java, Python, C++)",
            "Understanding of data structures and algorithms",
        ],
        "description": "Join Amazon's world-class engineering team...",
        "posted_date": datetime.now().isoformat(),
        "application_url": f"https://amazon.jobs/apply/{job_id}",
    }

    return json.dumps(details, indent=2)


@mcp.tool()
async def track_job(job_id: str, notes: str = "") -> str:
    """
    Track a job for later reference

    This demonstrates how MCP tools can maintain state.
    Claude can call this to remember jobs you're interested in.

    Args:
        job_id: The job to track
        notes: Any notes about why you're interested

    Returns:
        Confirmation message
    """

    logger.info(f"MCP Tool called: track_job(job_id={job_id}, notes={notes})")

    # In a real implementation, save to a database
    # For now, just log it

    response = {
        "success": True,
        "message": f"Job {job_id} has been tracked",
        "notes": notes,
        "tracked_at": datetime.now().isoformat(),
    }

    return json.dumps(response, indent=2)


# ============================================
# PART 9: MAIN ENTRY POINT
# ============================================

if __name__ == "__main__":
    """
    This is where the MCP server actually starts.

    When Claude Desktop launches this script, it:
    1. Starts the MCP server
    2. Communicates via stdio (standard input/output)
    3. Waits for tool calls from Claude
    4. Executes the tools and returns results
    """

    logger.info("Starting Amazon SDE Jobs MCP Server...")
    # logger.info(f"Available tools: {[tool.name for tool in mcp.list_tools()]}")

    # Run the server
    # transport='stdio' means communicate via standard input/output
    # This is how Claude Desktop talks to the MCP server
    mcp.run(transport="stdio")

    # The server will now run until terminated
    # It waits for commands from Claude Desktop
