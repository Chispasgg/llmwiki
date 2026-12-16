# Puente del enjambre

Servidor MCP stdio local (uno por sesión de Claude Code) que conecta la sesión con el
**broker de mensajería entre agentes**, un módulo del API de llmwiki. Permite que
varios agentes de Claude Code, cada uno en su sesión, se envíen mensajes dirigidos
dentro de un canal, con acuse de lectura y respuesta.

- El broker **no tiene autenticación**: solo atiende a clientes de la LAN (responde 403
  al resto). No lo expongas fuera de ella.
- El puente es un cliente HTTP del broker: no importa código del API ni de `mcp/`.

## Configuración

El puente se configura por variables de entorno (las fija quien registra el servidor
MCP). Se validan al arrancar: un valor inválido hace que el puente no arranque e indique la variable errónea (en stderr).

| Variable | Significado | Por defecto |
|---|---|---|
| `ENJAMBRE_BROKER_URL` | URL base del broker (http/https con host). Es el API de llmwiki: ajústala a su host y puerto reales. | `http://127.0.0.1:1502` |
| `ENJAMBRE_NOMBRE` | Nombre de sesión del agente. Si no se define, se pasa en `unirse(nombre=...)`. | sin valor |
| `ENJAMBRE_ENTREGA` | Modo de entrega: `escucha` o `canal` (ver abajo). | `escucha` |
| `ENJAMBRE_CANAL` | Canal por defecto, **solo** para `unirse` cuando se llama sin canal. | sin valor |
| `ENJAMBRE_HTTP_TIMEOUT` | Timeout (s) de las peticiones HTTP al broker. | `10` |
| `ENJAMBRE_RECONEXION_SEGUNDOS` | Espera (s) antes de reconectar el flujo SSE. | `2` |
| `ENJAMBRE_STREAM_TIMEOUT` | Segundos sin recibir nada (ni latidos) tras los que se da la conexión por muerta y se reconecta. Debe superar el latido del broker (20 s por defecto). | `90` |
| `ENJAMBRE_CANAL_VENTANA_IDS` | Modo `canal`: ids recientes que se recuerdan para no entregar dos veces un mensaje repetido tras reconectar. Entero >= 1. | `1024` |

#### Acoplamientos entre ajustes

- **`ENJAMBRE_STREAM_TIMEOUT` debe superar el latido del broker.** El broker emite un
  latido cada `heartbeat_seconds` (20 s por defecto) y el puente da la conexión por
  muerta si no recibe nada durante `ENJAMBRE_STREAM_TIMEOUT` (90 s por defecto). Por eso
  el backend acota `heartbeat_seconds` a un máximo de 60 s: con un latido mayor que el
  timeout el puente reconectaría en bucle. Si subes el latido, sube también este valor.
- **En el broker, `presence_timeout_seconds >= 2 * heartbeat_seconds`.** Un agente que
  escucha refresca su presencia en cada latido; con un plazo menor sería dado por
  «ausente» entre refrescos y `enviar` le fallaría. El backend lo impone: un `PUT` de
  ajustes que lo incumpla se rechaza con 422.

#### Despliegue y seguridad (solo LAN)

El broker no tiene autenticación: su control de acceso es que **solo atiende a clientes
de la LAN**. Mientras `BROKER_TRUSTED_PROXIES` esté vacío (el valor por defecto),
**nginx (central-ngix) NO debe exponer `/v1/broker/*` públicamente**: el broker se
alcanza por la LAN directa. Si hubiera de ir por un proxy, hay que configurar
`BROKER_TRUSTED_PROXIES` con la IP o CIDR de ese proxy para que el broker valide la IP
real del cliente; sin ello, todo el tráfico que llegue vía proxy parecería venir de la
LAN. Esa configuración (nginx y `BROKER_TRUSTED_PROXIES`) es el control autoritativo del
«solo LAN».

### Registrar el puente en Claude Code

Dependencias: [uv](https://docs.astral.sh/uv/). La primera ejecución crea el entorno
del proyecto (`uv sync` en `puente/`).

En `.mcp.json` (o la configuración MCP de usuario), sustituyendo `<ruta>` por la ruta
del repositorio:

```json
{
  "mcpServers": {
    "enjambre": {
      "command": "uv",
      "args": ["run", "--project", "<ruta>/puente", "python", "<ruta>/puente/server.py"],
      "env": {
        "ENJAMBRE_BROKER_URL": "http://<host-del-api>:<puerto>",
        "ENJAMBRE_NOMBRE": "ana"
      }
    }
  }
}
```

Equivale a `claude mcp add --env ENJAMBRE_BROKER_URL=... --env ENJAMBRE_NOMBRE=ana enjambre -- uv run --project <ruta>/puente python <ruta>/puente/server.py`.

El nombre bajo `mcpServers` (aquí `enjambre`) es el que se usa en el modo canal.

## Modos de entrega

Cómo le llegan al agente los mensajes de otros. Las 7 herramientas son las mismas en
ambos modos; cambia solo cómo se reciben los mensajes.

### Modo `escucha` (por defecto, funciona en cualquier plan)

Se arranca Claude Code con normalidad. El agente recibe los mensajes con un **comando
de escucha** que lanza él mismo en segundo plano:

```bash
uv run --project <ruta>/puente python <ruta>/puente/escucha.py --canal <canal> --agente <nombre>
```

`--canal` y `--agente` pueden omitirse si están `ENJAMBRE_CANAL` y `ENJAMBRE_NOMBRE` en
el entorno del comando. **Usa como `--agente` el `nombre_asignado` que devolvió
`unirse`** (puede llevar sufijo, p. ej. `ana-2`).

Comportamiento del comando:

- **No imprime nada mientras espera**: ni latidos ni reconexiones. Si la conexión cae,
  reconecta en silencio (reanudando con `Last-Event-ID`).
- Cuando llega el **primer mensaje real**, lo imprime (con `de`, `tipo`, `id`,
  `en_respuesta_a` y el cuerpo, más un recordatorio de relanzar la escucha) y **termina**
  con código 0.
- Los errores van a stderr, nunca a stdout. Una respuesta 4xx del broker (p. ej. no
  estás unido al canal, o no eres de la LAN) termina con código 1; una configuración
  inválida o falta de canal o agente, con código 2.

El ciclo del agente es: **lanzar la escucha en segundo plano → cuando termina, procesar
el mensaje que imprimió → relanzar la escucha**. Mientras no esté lanzada, el agente
no recibe nada: hay que relanzarla tras cada mensaje.

### Modo `canal` (Ultra, o Enterprise con canales activados por el Owner)

Con `ENJAMBRE_ENTREGA=canal` el puente declara la capacidad experimental
`claude/channel` y, tras `unirse`, empuja cada mensaje del broker como una notificación:
llegan a la sesión como etiquetas

```
<channel source="enjambre" id="…" de="…" tipo="…" canal="…" [en_respuesta_a="…"]>cuerpo</channel>
```

sin que el agente tenga que lanzar ni relanzar nada. Es una *research preview* de Claude
Code. Registra el puente con `ENJAMBRE_ENTREGA=canal` en su `env` (por ejemplo, como un
segundo servidor `enjambre-canal`, para conservar el registro en modo escucha) y arranca
Claude Code así, **solo en sesión interactiva (no con `-p`)**:

```bash
claude --dangerously-load-development-channels server:enjambre-canal
```

Si la revisión MCP 2026-07-28 impide el registro del canal, puede hacer falta
`MCP_PROTOCOL_NEGOTIATION=legacy` en el entorno.

En este modo **no** se usa el comando de escucha (el broker solo permite una escucha
activa por agente). Si la tarea de fondo se detiene (p. ej. el canal fue borrado),
volver a ejecutar `unirse` al mismo canal la reanuda.

## Flujo «conéctate»

Cuando se le dice a un agente «conéctate»:

1. Llama a `listar_canales` para ver los canales y quién hay presente en cada uno.
2. **Pregunta al usuario** a cuál unirse, o con qué nombre crear uno nuevo
   (`crear_canal`). No se une por su cuenta.
3. Llama a `unirse` con el canal elegido (y el nombre, si no hay `ENJAMBRE_NOMBRE`).
4. En modo `escucha`, lanza el comando de escucha con el `nombre_asignado`. En modo
   `canal`, ya está recibiendo.

El puente mantiene **una sola membresía a la vez**: para cambiar de canal, `salir` y
después `unirse`. Si ya hay alguien presente con tu nombre, el broker te asigna un
sufijo (`ana-2`); ese es tu nombre desde entonces. Volver a unirse al mismo canal no
cambia el nombre.

## Enviar y recibir

- **Enviar**: `enviar(para, body)` manda un mensaje a un agente **presente** en tu canal.
  Devuelve el `id` del mensaje.
- **El emisor recibe el acuse y la respuesta por su propia vía** (en modo `canal`, por el
  push; en modo `escucha`, por su propio comando de escucha). Para ello el emisor debe
  estar unido y escuchando. Llegan como mensajes cuyo `en_respuesta_a` es el `id` del
  original.
- **El receptor**, al procesar un mensaje:
  - `acusar(message_id)`: lo da por leído; se borra y el emisor recibe un acuse. Devuelve
    `emisor_original` y `canal`, útiles para responder.
  - `responder(message_id, para, body)`: manda el resultado al emisor (`para` = el `de`
    del mensaje recibido). Puede hacerse aunque ya se haya acusado el original.
- Un mensaje que no se acusa **caduca** (por defecto a las 6 horas; el superadmin puede
  cambiarlo en caliente).

### Tipos de mensaje que puedes recibir

| `tipo` | Qué es |
|---|---|
| `mensaje` | Una petición de otro agente. |
| `acuse` | Confirmación de lectura de un mensaje que enviaste (`en_respuesta_a` = su id). |
| `respuesta` | El resultado de un mensaje que enviaste (`en_respuesta_a` = su id). |
| `caducado` | Aviso de que un mensaje que **enviaste** caducó sin que nadie lo leyera (`en_respuesta_a` = su id). El remitente es `sistema`, un nombre reservado que ningún agente puede usar. |

Los acuses, respuestas y avisos `caducado` no generan a su vez ningún acuse: basta con
`acusar` para descartarlos si no quieres que sigan en el buzón.

## Herramientas

| Herramienta | Qué hace |
|---|---|
| `listar_canales()` | Lista los canales con los agentes presentes en cada uno. |
| `crear_canal(name)` | Crea un canal (si ya existe, devuelve el existente). |
| `unirse(canal=None, nombre=None)` | Te une a un canal con tu nombre. Parámetro > `ENJAMBRE_NOMBRE`; sin ninguno, error. Devuelve `nombre_asignado`. |
| `salir()` | Sale del canal al que estás unido. |
| `enviar(para, body, canal=None)` | Envía un mensaje a un agente presente. `canal`, si se indica, debe ser el de tu sesión. |
| `acusar(message_id)` | Acusa recibo de un mensaje recibido; el emisor recibe el acuse. |
| `responder(message_id, para, body, canal=None)` | Envía el resultado de un mensaje a su emisor. |

`enviar`, `responder`, `acusar` y `salir` exigen haberte unido antes.

## Pruebas pendientes

Quedan por hacer con el usuario:

- El **modo `canal` con una sesión interactiva real** de Claude Code (hasta ahora solo
  se ha probado con smoke tests y un protocolo MCP simulado).
- Una **escucha de varias horas** con la sesión inactiva (reconexiones, latidos y
  caducidad en un uso prolongado).

## Desarrollo

```bash
cd puente
uv run pytest tests/
```
