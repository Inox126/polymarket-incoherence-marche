"""Client HTTP commun : délais généreux et nouvelles tentatives sur erreur réseau."""

import time

import httpx


class RetryClient(httpx.Client):
    """Réessaie 3 fois (pause croissante) sur erreur réseau ou réponse 429/5xx."""

    def request(self, method, url, **kwargs):
        for attempt in range(4):
            try:
                r = super().request(method, url, **kwargs)
                if (r.status_code != 429 and r.status_code < 500) or attempt == 3:
                    return r
            except httpx.TransportError:
                if attempt == 3:
                    raise
            time.sleep(2 * (attempt + 1))


def make_client() -> httpx.Client:
    return RetryClient(timeout=httpx.Timeout(60, connect=20), follow_redirects=True,
                       headers={"User-Agent": "polymarket-incoherences/0.1"})
