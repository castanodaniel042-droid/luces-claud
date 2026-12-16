# Luces Smart Life para Claude

## Variables de entorno (en el panel de tu hosting, nunca en el código)
- TUYA_ACCESS_ID
- TUYA_ACCESS_KEY
- TUYA_ENDPOINT = https://openapi.tuyaus.com
- MCP_AUTH_TOKEN = una clave larga inventada por ti (mín. 24 caracteres)

## Comandos del hosting
- Build:  pip install -r requirements.txt
- Start:  uvicorn server:app --host 0.0.0.0 --port $PORT

## Añadir a Claude (desde un computador)
Customize > Connectors > Add > Custom > Web
- URL: https://TU-APP.ejemplo.com/mcp
- Encabezado: Authorization = Bearer <tu MCP_AUTH_TOKEN>
Luego, en el chat del celular: "+" y activa el conector.

## Prueba rápida
https://TU-APP.ejemplo.com/health debe responder "ok".
