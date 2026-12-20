
"""Synchronise published journal entries from GitHub Projects."""

import json
import os
import re
import unicodedata
from datetime import date
from pathlib import Path
from urllib.request import Request, urlopen


# =========================
# Configuration
# =========================

OWNER = "devSinanT"
PROJECT_NUMBER = 3

PROJECT_URL = (
    f"https://github.com/users/{OWNER}/projects/{PROJECT_NUMBER}"
)

API_URL = "https://api.github.com/graphql"

ROOT = Path(__file__).resolve().parents[1]
JOURNAL_DIR = ROOT / "journal"
INDEX_FILE = JOURNAL_DIR / ".index.json"
README_FILE = ROOT / "README.md"

START_MARKER = "<!-- JOURNAL:START -->"
END_MARKER = "<!-- JOURNAL:END -->"


# =========================
# GitHub GraphQL query
# =========================

QUERY = """
query($owner: String!, $number: Int!, $cursor: String) {
  user(login: $owner) {
    projectV2(number: $number) {
      items(first: 50, after: $cursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          fullDatabaseId
          isArchived
          content {
            ... on DraftIssue {
              title
              body
            }
            ... on Issue {
              title
              body
            }
          }
          status: fieldValueByName(name: "Status") {
            ... on ProjectV2ItemFieldSingleSelectValue {
              name
            }
          }
          entryType: fieldValueByName(name: "Entry Type") {
            ... on ProjectV2ItemFieldSingleSelectValue {
              name
            }
          }
          domain: fieldValueByName(name: "Domain") {
            ... on ProjectV2ItemFieldSingleSelectValue {
              name
            }
          }
          origin: fieldValueByName(name: "Origin") {
            ... on ProjectV2ItemFieldSingleSelectValue {
              name
            }
          }
          publishedOn: fieldValueByName(name: "Published on") {
            ... on ProjectV2ItemFieldDateValue {
              date
            }
          }
        }
      }
    }
  }
}
"""


# =========================
# API functions
# =========================

def fetch_items():
    """Fetch all project items using cursor pagination."""

    token = os.environ.get("PROJECT_TOKEN")

    if not token:
        raise RuntimeError("PROJECT_TOKEN is missing.")

    cursor = None
    items = []

    while True:
        payload = {
            "query": QUERY,
            "variables": {
                "owner": OWNER,
                "number": PROJECT_NUMBER,
                "cursor": cursor,
            },
        }

        request = Request(
            API_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "Second-Cyber-Brain",
            },
            method="POST",
        )

        with urlopen(request, timeout=30) as response:
            result = json.load(response)

        if result.get("errors"):
            raise RuntimeError(
                f"GitHub GraphQL error: {result['errors']}"
            )

        project = (result["data"]["user"] or {}).get(
            "projectV2"
        )

        if not project:
            raise RuntimeError("GitHub Project not found.")

        connection = project["items"]
        items.extend(connection["nodes"])

        page_info = connection["pageInfo"]

        if not page_info["hasNextPage"]:
            break

        cursor = page_info["endCursor"]

    return items


def field_name(item, field):
    """Return a single-select field value."""

    return (item.get(field) or {}).get("name", "")


# =========================
# Markdown functions
# =========================

def slugify(text):
    """Convert a title into a safe filename."""

    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower()

    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def load_index():
    """Load previously exported journal entries."""

    if INDEX_FILE.exists():
        return json.loads(
            INDEX_FILE.read_text(encoding="utf-8")
        )

    return {}


def prepare_exports(items, index):
    """Prepare and validate all eligible journal entries."""

    exports = []

    for item in items:
        if item.get("isArchived"):
            continue

        if field_name(item, "status") != "Published":
            continue

        if field_name(item, "entryType") != "Journal Entry":
            continue

        content = item.get("content") or {}
        title = content.get("title", "").strip()
        body = content.get("body", "").strip()

        published_on = (
            item.get("publishedOn") or {}
        ).get("date")

        if not title or not body or not published_on:
            raise ValueError(
                "Published entries require a title, "
                "body and publication date."
            )

        year = str(date.fromisoformat(published_on).year)

        match = re.match(
            r"^(\d{3,})\s*[-–—]\s*(.+)$",
            title,
        )

        if not match:
            raise ValueError(
                f"Invalid journal title: {title}. "
                "Expected: 001 - Entry title"
            )

        number = match.group(1)
        slug = slugify(match.group(2))

        if not slug:
            raise ValueError(f"Invalid filename: {title}")

        item_id = item["id"]

        for existing_id, existing in index.items():
            if (
                existing_id != item_id
                and int(existing["number"]) == int(number)
            ):
                raise ValueError(
                    f"Journal number already used: {number}"
                )

        # Keep existing file paths stable after title edits.
        previous = index.get(item_id)

        if previous and previous["number"] != number:
            raise ValueError(
                f"Changing a published entry number is "
                f"not supported: {title}"
            )

        relative_path = (
            previous["path"]
            if previous
            else f"journal/{year}/{number}-{slug}.md"
        )

        target = (ROOT / relative_path).resolve()

        if not target.is_relative_to(JOURNAL_DIR.resolve()):
            raise ValueError("Invalid journal output path.")

        if target.exists() and not previous:
            raise RuntimeError(
                f"File already exists: {relative_path}"
            )

        project_link = (
            f"{PROJECT_URL}?pane=issue"
            f"&itemId={item['fullDatabaseId']}"
        )

        domain = field_name(item, "domain") or "Unclassified"
        origin = field_name(item, "origin") or "Unspecified"

        markdown = (
            f"# {title}\n\n"
            f"**Published:** {published_on}  \n"
            f"**Domain:** {domain}  \n"
            f"**Origin:** {origin}\n\n"
            f"---\n\n"
            f"{body}\n\n"
            f"---\n\n"
            f"[Original project entry]({project_link})"
            f" · [About this project](../../ABOUT.md)\n"
        )

        index[item_id] = {
            "number": number,
            "title": title,
            "date": published_on,
            "domain": domain,
            "path": relative_path,
        }

        exports.append((target, markdown))

    return exports


def prepare_readme(index):
    """Generate the journal section of the README."""

    entries = sorted(
        index.values(),
        key=lambda entry: (
            entry["date"],
            int(entry["number"]),
        ),
        reverse=True,
    )

    lines = [
        "| Entry | Title | Domain | Published |",
        "| --- | --- | --- | --- |",
    ]

    for entry in entries:
        title = entry["title"].replace("|", r"\|")
        domain = entry["domain"].replace("|", r"\|")

        lines.append(
            f"| {entry['number']} "
            f"| [{title}]({entry['path']}) "
            f"| {domain} "
            f"| {entry['date']} |"
        )

    table = (
        "\n".join(lines)
        if entries
        else "No entries published yet."
    )

    readme = README_FILE.read_text(encoding="utf-8")

    before, found_start, remainder = readme.partition(
        START_MARKER
    )

    _, found_end, after = remainder.partition(END_MARKER)

    if not found_start or not found_end:
        raise RuntimeError("README journal markers missing.")

    return (
        before
        + START_MARKER
        + "\n\n"
        + table
        + "\n\n"
        + END_MARKER
        + after
    )


# =========================
# Main program
# =========================

def main():
    """Synchronise published journal entries."""

    items = fetch_items()
    index = load_index()

    exports = prepare_exports(items, index)
    readme = prepare_readme(index)

    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)

    for target, markdown in exports:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")

    INDEX_FILE.write_text(
        json.dumps(
            index,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        ) + "\n",
        encoding="utf-8",
    )

    README_FILE.write_text(readme, encoding="utf-8")

    print(f"Processed project items: {len(items)}")
    print(f"Published entries synchronised: {len(exports)}")
    print(f"Total archived journal entries: {len(index)}")


if __name__ == "__main__":
    main()
