import base64
import datetime
import hashlib
import logging
import os
import re
from typing import Any, Union
import requests
import json
from pathlib import Path
import tempfile

# Mocks para standalone
FOUND_PLAYWRIGHT = False
DIR_HOME = Path.home()
DIR_TEMP = Path(tempfile.gettempdir())
class MockConfig:
    def has_section(self, name): return False
    def get(self, name, key, default=None): return None
    def write(self, f): pass
    def __setitem__(self, name, value): pass
    def __getitem__(self, name): return {}
_config = MockConfig()

def _parse_performers(performers: str, roles: Union[list[str], set[str]] = None) -> dict[str, list]:
    people = {}
    for p in performers.split(" - "):
        if regex := re.search(r"(^.*[A-Za-z]\.|^.*&.*|[\d\s\w].*?)(?:, )(.*)", p.rstrip()):
            people[regex.groups()[0]] = regex.groups()[1].split(", ")

    credits = {}
    if roles is None:
        roles = set(c for r in people.values() for c in r)
    elif "Composers" in roles:
        roles.remove("Composers")
        credits["composers"] = sorted({p for cr in {"Composer", "ComposerLyricist", "Lyricist", "Writer"} for p, r in people.items() if cr in r})
    for role in roles:
        credits["_".join(re.findall(r"(?:[A-Z][a-z]+)(?:-[A-Z][a-z]+)?", role)).lower()] = [p for p, r in people.items() if role in r]
    return credits

class PrivateAPI:
    _FLOWS = {"password"}
    _NAME = "PrivateAPI"

    API_URL = "https://www.qobuz.com/api.json/0.2"
    WEB_URL = "https://play.qobuz.com"

    def __init__(self, *, flow: str = None, **kwargs) -> None:
        self.session = requests.Session()
        self.set_flow(flow, **{k: v for k, v in kwargs.items() if k in ['app_id', 'app_secret', 'auth_token', 'browser', 'save']})

    def _get_json(self, url: str, **kwargs) -> dict:
        return self._request("get", url, **kwargs).json()

    def _get_json_secret(self, url: str, signature: str, **kwargs) -> dict:
        params = kwargs.pop("params", {})
        timestamp = datetime.datetime.now().timestamp()
        params["request_ts"] = timestamp
        params["request_sig"] = hashlib.md5(
            f"{signature}{timestamp}{self._app_secret}".encode()
        ).hexdigest()
        return self._get_json(url, params=params, **kwargs)

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        r = self.session.request(method, url, **kwargs)
        if r.status_code not in range(200, 299):
            try:
                error = r.json()
                raise RuntimeError(f"{error.get('code', 'Unknown')} {error.get('message', r.text)}")
            except:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text}")
        return r

    def _set_app_credentials(self, app_id: str, app_secret: str) -> None:
        if not app_id or not app_secret:
            js = re.search(
                "/resources/.*/bundle.js",
                self.session.get(f"{self.WEB_URL}/login").text,
            ).group(0)
            bundle = self.session.get(f"{self.WEB_URL}{js}").text
            self.session.headers["X-App-Id"] = re.search(
                '(?:production:{api:{appId:")(.*?)(?:",appSecret)', bundle
            ).group(1)
            app_secrets = [
                base64.b64decode("".join((s, *m.groups()))[:-44]).decode()
                for s, m in (
                    (
                        s,
                        re.search(
                            f'(?:{c.capitalize()}",info:")(.*?)(?:",extras:")'
                            '(.*?)(?:"},{offset)',
                            bundle,
                        ),
                    )
                    for s, c in re.findall(
                        r'(?:[a-z].initialSeed\(")(.*?)'
                        r'(?:",window.utimezone.)(.*?)\)',
                        bundle,
                    )
                )
                if m
            ]
            self._sub = False
            logger = logging.getLogger()
            logging_level = logger.getEffectiveLevel()
            logger.setLevel(logging.CRITICAL)
            for app_secret in app_secrets:
                try:
                    self._app_secret = app_secret
                    self.get_track_file_url(24393138, 5)
                    break
                except RuntimeError:
                    continue
            else:
                raise RuntimeError("No valid app secret could be found.")
            logger.setLevel(logging_level)
        else:
            self._app_secret = app_secret
            self.session.headers["X-App-Id"] = app_id

    def set_flow(self, flow: str, *, app_id: str = None, app_secret: str = None, auth_token: str = None, browser: bool = False, save: bool = True) -> None:
        self._flow = flow
        self._save = save
        self._browser = browser and FOUND_PLAYWRIGHT
        if self._browser != browser:
            logging.warning(
                "The Playwright web framework was not found, so "
                "user authentication via the Qobuz login page is "
                "unavailable."
            )
        app_id = app_id or os.environ.get("QOBUZ_PRIVATE_APP_ID")
        app_secret = app_secret or os.environ.get("QOBUZ_PRIVATE_APP_SECRET")
        if (app_id is None or app_secret is None) and auth_token is not None:
            raise ValueError("App credentials are required when an user authentication token is provided.")
        self._set_app_credentials(app_id, app_secret)

    def set_auth_token(self, auth_token: str = None, **kwargs) -> None:
        if auth_token:
            self.session.headers["X-User-Auth-Token"] = auth_token

    def get_track_file_url(self, track_id: Union[int, str], format_id: Union[int, str] = 27) -> dict[str, Any]:
        if int(format_id) not in {5, 6, 7, 27}:
            raise ValueError("Invalid format ID. Valid values: 5,6,7,27")
        return self._get_json_secret(
            f"{self.API_URL}/track/getFileUrl",
            f"trackgetFileUrlformat_id{format_id}intentstreamtrack_id{track_id}",
            params={
                "track_id": track_id,
                "format_id": format_id,
                "intent": "stream",
            },
        )

    def search(self, query: str, *, new_release: bool = False, limit: int = 10) -> dict[str, Any]:
        if new_release:
            query += " #NewRelease"
        return self._get_json(f"{self.API_URL}/catalog/search", params={"query": query, "limit": limit})

    def get_track(self, track_id: Union[int, str]) -> dict[str, Any]:
        return self._get_json(f"{self.API_URL}/track/get", params={"track_id": track_id})

    def get_album(self, album_id: str) -> dict[str, Any]:
        return self._get_json(f"{self.API_URL}/album/get", params={"album_id": album_id})

def obtener_metadata_cancion(nombre_cancion: str, new_release: bool = False, guardar_portada: bool = True, ruta_portada: str = "portada.jpg"):
    """
    Busca por nombre de canción y obtiene metadata completa (incluyendo ISRC y portada del álbum).
    
    Args:
        nombre_cancion (str): Nombre de la canción (e.g., "Camera Ed Sheeran").
        new_release (bool): Filtra para lanzamientos próximos/nuevos.
        guardar_portada (bool): Descarga la portada.
        ruta_portada (str): Nombre del archivo de portada.
    """
    api = PrivateAPI(flow=None)
    
    # Búsqueda
    results = api.search(nombre_cancion, new_release=new_release, limit=5)
    tracks = results.get('tracks', {}).get('items', [])
    
    if not tracks:
        print("No se encontró la canción.")
        return
    
    # Toma la primera coincidencia
    track = tracks[0]
    track_id = track['id']
    full_track = api.get_track(track_id)  # Metadata completa
    
    # Imprime metadata
    print("=== METADATA DE LA CANCIÓN ===")
    print(f"Título: {full_track['title']}")
    print(f"Artista: {full_track['performer']['name']}")
    print(f"Álbum: {full_track['album']['title']}")
    print(f"Duración: {full_track['duration']}s")
    print(f"ISRC: {full_track['isrc']}")
    print(f"Fecha de lanzamiento: {full_track['release_date_original']}")
    print(f"Streamable: {full_track['streamable']}")
    print(f"Hi-Res: {full_track['hires']}")
    print(f"Performers: {full_track['performers']}")
    
    # Portada del álbum
    album_id = full_track['album']['id']
    album = api.get_album(album_id)
    if album['image']:
        portada_url = album['image']['large']
        print(f"\nURL de portada: {portada_url}")
        if guardar_portada:
            response = requests.get(portada_url)
            if response.status_code == 200:
                with open(ruta_portada, 'wb') as f:
                    f.write(response.content)
                print(f"Portada guardada en: {ruta_portada}")
    
    # Guarda JSON completo
    data = {'track': full_track, 'album': album}
    with open(f"metadata_{nombre_cancion.replace(' ', '_')}.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    print(f"\nMetadata completa guardada en: metadata_{nombre_cancion.replace(' ', '_')}.json")

# Ejemplo de uso (cambia por tu canción)
if __name__ == "__main__":
    obtener_metadata_cancion("Camera Ed Sheeran", new_release=True)  # Ejemplo próximo (octubre 2025)
