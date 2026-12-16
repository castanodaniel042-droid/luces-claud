"""Servidor MCP para controlar luces de Smart Life / Tuya desde Claude.

Variables de entorno (NUNCA las pongas en el código):
  TUYA_ACCESS_ID     Access ID del proyecto en iot.tuya.com
  TUYA_ACCESS_KEY    Access Secret del proyecto
  TUYA_ENDPOINT      Opcional. Por defecto https://openapi.tuyaus.com (Western America)
  MCP_AUTH_TOKEN     Clave que tú inventas (mín. 24 caracteres). Claude la enviará
                     como "Authorization: Bearer <clave>" en cada petición.

Arranque:  uvicorn server:app --host 0.0.0.0 --port $PORT
"""

import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlencode

import httpx
from mcp.server.fastmcp import FastMCP

# --------------------------------------------------------------------------
# Configuración
# --------------------------------------------------------------------------

def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Falta la variable de entorno {name}")
    return value


ACCESS_ID = _require("TUYA_ACCESS_ID")
ACCESS_KEY = _require("TUYA_ACCESS_KEY")
ENDPOINT = os.environ.get("TUYA_ENDPOINT", "https://openapi.tuyaus.com").rstrip("/")
MCP_TOKEN = _require("MCP_AUTH_TOKEN")
if len(MCP_TOKEN) < 24:
    raise RuntimeError("MCP_AUTH_TOKEN debe tener al menos 24 caracteres")

# Categorías de Tuya que corresponden a luces (dj = bombilla, dd = tira LED, etc.)
LIGHT_CATEGORIES = {"dj", "dd", "xdd", "fwd", "dc", "tgq", "tyndj"}

# --------------------------------------------------------------------------
# Cliente de la API de Tuya (firma HMAC-SHA256 con token)
# --------------------------------------------------------------------------

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_client = httpx.AsyncClient(timeout=15)
_token: dict = {"value": None, "expires_at": 0.0}
_devices_cache: dict = {"data": None, "at": 0.0}


def _sign(token: str, t: str, method: str, path_with_query: str, body: str) -> str:
    content_sha = hashlib.sha256(body.encode()).hexdigest() if body else EMPTY_SHA256
    string_to_sign = f"{method}\n{content_sha}\n\n{path_with_query}"
    message = ACCESS_ID + token + t + string_to_sign
    return hmac.new(ACCESS_KEY.encode(), message.encode(), hashlib.sha256).hexdigest().upper()


async def _request(method: str, path: str, params: dict | None = None,
                   body: dict | None = None, use_token: bool = True, _retry: bool = True):
    path_with_query = path
    if params:
        path_with_query += "?" + urlencode(sorted(params.items()))
    body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
    token = await _get_token() if use_token else ""
    t = str(int(time.time() * 1000))
    headers = {
        "client_id": ACCESS_ID,
        "sign": _sign(token, t, method, path_with_query, body_str),
        "t": t,
        "sign_method": "HMAC-SHA256",
        "Content-Type": "application/json",
    }
    if use_token:
        headers["access_token"] = token

    resp = await _client.request(method, ENDPOINT + path_with_query,
                                 headers=headers, content=body_str or None)
    data = resp.json()
    if not data.get("success"):
        # 1010 = token inválido/expirado: renovar una vez y reintentar
        if use_token and _retry and data.get("code") == 1010:
            _token["value"] = None
            return await _request(method, path, params, body, use_token, _retry=False)
        raise RuntimeError(f"Error de Tuya {data.get('code')}: {data.get('msg')}")
    return data.get("result")


async def _get_token() -> str:
    if _token["value"] and time.time() < _token["expires_at"] - 60:
        return _token["value"]
    result = await _request("GET", "/v1.0/token", params={"grant_type": 1}, use_token=False)
    _token["value"] = result["access_token"]
    _token["expires_at"] = time.time() + int(result["expire_time"])
    return _token["value"]


async def _all_devices(force: bool = False) -> list[dict]:
    if not force and _devices_cache["data"] and time.time() - _devices_cache["at"] < 60:
        return _devices_cache["data"]
    devices, last_row_key = [], None
    while True:
        params = {"size": 100}
        if last_row_key:
            params["last_row_key"] = last_row_key
        result = await _request("GET", "/v1.0/iot-01/associated-users/devices", params=params)
        devices.extend(result.get("devices", []))
        if not result.get("has_more"):
            break
        last_row_key = result.get("last_row_key")
    _devices_cache.update(data=devices, at=time.time())
    return devices


async def _resolve(name_or_id: str) -> list[dict]:
    """Devuelve los dispositivos que coinciden. 'todas' = todas las luces."""
    devices = await _all_devices()
    key = name_or_id.strip().lower()
    if key in {"all", "todas", "todo", "todas las luces"}:
        return [d for d in devices if d.get("category") in LIGHT_CATEGORIES]
    exact = [d for d in devices if d["id"] == name_or_id.strip()
             or d.get("name", "").lower() == key]
    if exact:
        return exact
    partial = [d for d in devices if key in d.get("name", "").lower()]
    if not partial:
        names = ", ".join(d.get("name", d["id"]) for d in devices) or "(ninguno)"
        raise RuntimeError(f"No encontré '{name_or_id}'. Dispositivos disponibles: {names}")
    return partial


async def _functions(device_id: str) -> dict:
    """Mapa código -> definición de las funciones que acepta el dispositivo."""
    result = await _request("GET", f"/v1.0/devices/{device_id}/specifications")
    return {f["code"]: f for f in result.get("functions", [])}


async def _send(device_id: str, commands: list[dict]) -> None:
    await _request("POST", f"/v1.0/devices/{device_id}/commands", body={"commands": commands})


# --------------------------------------------------------------------------
# Herramientas MCP
# --------------------------------------------------------------------------

mcp = FastMCP("luces-smart-life", host="0.0.0.0", stateless_http=True, json_response=True)


@mcp.tool()
async def list_devices() -> str:
    """Lista los dispositivos de Smart Life con su nombre, estado en línea y categoría."""
    devices = await _all_devices(force=True)
    if not devices:
        return "No hay dispositivos vinculados al proyecto de Tuya."
    lines = []
    for d in devices:
        kind = "luz" if d.get("category") in LIGHT_CATEGORIES else f"categoría {d.get('category')}"
        online = "en línea" if d.get("online") else "sin conexión"
        lines.append(f"- {d.get('name')} ({kind}, {online}, id {d['id']})")
    return "\n".join(lines)


@mcp.tool()
async def turn_on(device: str) -> str:
    """Enciende una luz. 'device' es el nombre (o parte del nombre) o el id. Usa 'todas' para todas las luces."""
    return await _set_power(device, True)


@mcp.tool()
async def turn_off(device: str) -> str:
    """Apaga una luz. 'device' es el nombre (o parte del nombre) o el id. Usa 'todas' para todas las luces."""
    return await _set_power(device, False)


async def _set_power(device: str, on: bool) -> str:
    targets = await _resolve(device)
    if not targets:
        return "No hay luces que coincidan."
    done = []
    for d in targets:
        funcs = await _functions(d["id"])
        code = next((c for c in ("switch_led", "switch_1", "switch") if c in funcs), "switch_led")
        await _send(d["id"], [{"code": code, "value": on}])
        done.append(d.get("name", d["id"]))
    return f"{'Encendí' if on else 'Apagué'}: {', '.join(done)}."


@mcp.tool()
async def set_brightness(device: str, percent: int) -> str:
    """Ajusta el brillo de una luz de 1 a 100 por ciento. Usa 'todas' para todas las luces."""
    if not 1 <= percent <= 100:
        raise RuntimeError("El brillo debe estar entre 1 y 100.")
    targets = await _resolve(device)
    done = []
    for d in targets:
        funcs = await _functions(d["id"])
        code = next((c for c in ("bright_value_v2", "bright_value") if c in funcs), None)
        if not code:
            done.append(f"{d.get('name')} (no admite brillo)")
            continue
        rng = json.loads(funcs[code].get("values") or "{}")
        lo, hi = rng.get("min", 10), rng.get("max", 1000)
        value = round(lo + (hi - lo) * percent / 100)
        await _send(d["id"], [{"code": code, "value": value}])
        done.append(f"{d.get('name')} ({percent}%)")
    return "Brillo ajustado: " + ", ".join(done) + "."


@mcp.tool()
async def get_status(device: str) -> str:
    """Muestra el estado actual (encendida, brillo, etc.) de una luz."""
    targets = await _resolve(device)
    lines = []
    for d in targets:
        status = await _request("GET", f"/v1.0/devices/{d['id']}/status")
        pairs = ", ".join(f"{s['code']}={s['value']}" for s in status)
        lines.append(f"- {d.get('name')}: {pairs}")
    return "\n".join(lines) or "Sin datos."


# --------------------------------------------------------------------------
# Aplicación ASGI con autenticación por clave
# --------------------------------------------------------------------------

class BearerAuth:
    """Rechaza cualquier petición sin 'Authorization: Bearer <MCP_AUTH_TOKEN>'."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            if scope["path"] == "/health":
                await _respond(send, 200, b"ok")
                return
            supplied = dict(scope["headers"]).get(b"authorization", b"").decode()
            if not hmac.compare_digest(supplied, f"Bearer {MCP_TOKEN}"):
                await _respond(send, 401, b"unauthorized")
                return
        await self.inner(scope, receive, send)


async def _respond(send, status: int, body: bytes):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": body})


app = BearerAuth(mcp.streamable_http_app())
