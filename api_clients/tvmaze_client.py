import requests
import logging
import math
import random
import threading
import time
import urllib.parse

from utils.api_utils import ttl_cache

logger = logging.getLogger(__name__)

BASE_URL = "https://api.tvmaze.com"

_thread_local = threading.local()
_ORIGINAL_REQUESTS_GET = requests.get


def _get_session() -> requests.Session:
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = requests.Session()
        _thread_local.session = session
    return session


def _http_get(url: str, **kwargs) -> requests.Response:
    getter = requests.get if requests.get is not _ORIGINAL_REQUESTS_GET else _get_session().get
    max_attempts = 4
    for attempt in range(max_attempts):
        response = getter(url, **kwargs)
        if response.status_code != 429 or attempt == max_attempts - 1:
            return response
        retry_after = response.headers.get("Retry-After") if hasattr(response, "headers") else None
        if hasattr(response, "close"):
            response.close()
        delay: float | None = None
        if retry_after is not None:
            try:
                parsed = float(retry_after)
                if math.isfinite(parsed) and parsed >= 0:
                    delay = min(parsed, 10.0)
            except (TypeError, ValueError):
                pass
        if delay is None:
            delay = min(10.0, (1.5 * (2 ** attempt)) + random.uniform(0.1, 0.6))
        time.sleep(max(0.1, delay))

class TVMazeError(Exception):
    """Base exception for TVMaze API errors."""
    pass

class TVMazeConnectionError(TVMazeError):
    """Raised when a network problem occurs."""
    pass

class TVMazeAPIError(TVMazeError):
    """Raised when the API returns an error code (HTTP 4xx/5xx)."""
    pass

def search_shows(query: str) -> list[dict]:
    """
    Searches for TV shows on TVMaze.
    Returns a list of show dictionaries.
    """
    encoded_query = urllib.parse.quote(query)
    url = f"{BASE_URL}/search/shows?q={encoded_query}"

    try:
        response = _http_get(url, timeout=10)
        response.raise_for_status()
        data = response.json()
        
        results = []
        for item in data:
            show = item.get('show')
            if not show:
                continue
            results.append(show)
        return results
    except requests.exceptions.RequestException as e:
        logger.error(f"Error searching TVMaze for '{query}': {e}")
        raise TVMazeConnectionError(f"Connection error: {e}") from e
    except ValueError as e:
        logger.error(f"Error parsing TVMaze response for '{query}': {e}")
        raise TVMazeAPIError(f"Invalid API response: {e}") from e

@ttl_cache(seconds=600, maxsize=512)
def _get_show_details_cached(tvmaze_id: int, embed_key: tuple[str, ...]) -> dict:
    url = f"{BASE_URL}/shows/{tvmaze_id}"
    params = {}
    if len(embed_key) == 1:
        params['embed'] = embed_key[0]
    elif len(embed_key) > 1:
        params['embed[]'] = list(embed_key)

    try:
        response = _http_get(url, params=params, timeout=10)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error fetching TVMaze details for ID {tvmaze_id}: {e}")
        raise TVMazeConnectionError(f"Connection error: {e}") from e

def get_show_details(tvmaze_id: int, embed: str | list[str] | tuple[str, ...] = None) -> dict:
    """
    Gets detailed information for a specific TV show by its TVMaze ID.
    """
    if not embed:
        embed_key: tuple[str, ...] = ()
    elif isinstance(embed, str):
        cleaned = embed.strip()
        embed_key = (cleaned,) if cleaned else ()
    else:
        embed_key = tuple(sorted({e.strip() for e in embed if isinstance(e, str) and e.strip()}))
    return _get_show_details_cached(tvmaze_id, embed_key)

get_show_details.cache_clear = _get_show_details_cached.cache_clear  # type: ignore[attr-defined]

def lookup_show_by_imdb(imdb_id: str) -> dict:
    """
    Looks up a show on TVMaze using an IMDB ID.
    """
    url = f"{BASE_URL}/lookup/shows?imdb={imdb_id}"
    try:
        response = _http_get(url, timeout=10, allow_redirects=True)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error looking up show by IMDB ID {imdb_id}: {e}")
        raise TVMazeConnectionError(f"Connection error: {e}") from e

def lookup_show_by_thetvdb(thetvdb_id: int) -> dict:
    """
    Looks up a show on TVMaze using a TheTVDB ID.
    """
    url = f"{BASE_URL}/lookup/shows?thetvdb={thetvdb_id}"
    try:
        response = _http_get(url, timeout=10, allow_redirects=True)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error looking up show by TheTVDB ID {thetvdb_id}: {e}")
        raise TVMazeConnectionError(f"Connection error: {e}") from e

def get_episode_by_id(episode_id: int) -> dict:
    """
    Gets detailed information for a specific episode by its TVMaze ID.
    """
    url = f"{BASE_URL}/episodes/{episode_id}"
    try:
        response = _http_get(url, timeout=10)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error fetching TVMaze episode details for ID {episode_id}: {e}")
        raise TVMazeConnectionError(f"Connection error: {e}") from e

@ttl_cache(seconds=600, maxsize=512)
def get_show_episodes(tvmaze_id: int) -> list[dict]:
    """
    Gets a list of all episodes for a specific TV show by its TVMaze ID.
    """
    url = f"{BASE_URL}/shows/{tvmaze_id}/episodes"
    try:
        response = _http_get(url, timeout=10)
        if response.status_code == 404:
            return []
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error fetching TVMaze episodes for show ID {tvmaze_id}: {e}")
        raise TVMazeConnectionError(f"Connection error: {e}") from e

