from dataclasses import dataclass
from datetime import date
from urllib.parse import quote

import requests


_API_URL = "https://api.hardcover.app/v1/graphql"
_AUTHOR_RELEASES_QUERY = """
query AuthorReleases($name: String!, $start: date!, $end: date!, $offset: Int!) {
  authors(where: {name: {_eq: $name}, canonical_id: {_is_null: true}}, limit: 2) {
    id
  }
  books(
    where: {
      contributions: {author: {name: {_eq: $name}, canonical_id: {_is_null: true}}}
      canonical_id: {_is_null: true}
      release_date: {_gte: $start, _lte: $end}
    }
    order_by: [{release_date: desc}, {id: asc}]
    limit: 50
    offset: $offset
  ) {
    id
    title
    slug
    release_date
    canonical_id
    contributions { author { name } }
  }
}
"""


class HardcoverError(Exception):
    """The Hardcover release lookup failed."""


@dataclass(frozen=True)
class Release:
    work_id: str
    title: str
    release_date: date
    url: str
    authors: tuple[str, ...]


def get_author_releases(author_name: str, *, api_token: str, start: date, end: date) -> list[Release] | None:
    """Return original works in the date range, or None if the author match is ambiguous or missing."""
    variables = {"name": author_name, "start": start.isoformat(), "end": end.isoformat(), "offset": 0}
    releases: dict[str, Release] = {}
    while True:
        try:
            response = requests.post(
                _API_URL,
                headers={"Authorization": f"Bearer {api_token}"},
                json={"query": _AUTHOR_RELEASES_QUERY, "variables": {**variables}},
                timeout=(5, 15),
                allow_redirects=False,
            )
        except requests.RequestException:
            raise HardcoverError("Could not reach Hardcover") from None
        if response.status_code != 200:
            raise HardcoverError(f"Hardcover returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError:
            raise HardcoverError("Hardcover returned invalid JSON") from None
        data = payload.get("data") if isinstance(payload, dict) and not payload.get("errors") else None
        if not isinstance(data, dict) or not isinstance(data.get("authors"), list) or not isinstance(data.get("books"), list):
            raise HardcoverError("Hardcover rejected the release query or returned incomplete data")
        if len(data["authors"]) != 1:
            return None

        for book in data["books"]:
            if not isinstance(book, dict) or book.get("canonical_id") is not None:
                continue
            work_id, title, slug = book.get("id"), book.get("title"), book.get("slug")
            try:
                published = date.fromisoformat(book.get("release_date"))
            except (TypeError, ValueError):
                continue
            if not isinstance(work_id, int) or not isinstance(title, str) or not title.strip():
                continue
            if not isinstance(slug, str) or not slug or not start <= published <= end:
                continue
            authors = {author_name}
            for contribution in book.get("contributions") or []:
                author = contribution.get("author") if isinstance(contribution, dict) else None
                if isinstance(author, dict) and isinstance(author.get("name"), str) and author["name"].strip():
                    authors.add(author["name"])
            work_id = str(work_id)
            url = f"https://hardcover.app/books/{quote(slug, safe='')}"
            releases[work_id] = Release(work_id, title, published, url, tuple(sorted(authors)))

        if len(data["books"]) < 50:
            return list(releases.values())
        variables["offset"] += 50
