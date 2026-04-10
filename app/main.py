import json
import logging
import os
import shlex
import time
import uuid
import base64
import mimetypes
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import parse, request as urlrequest

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from redis import Redis

load_dotenv(override=True)

log_level = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, log_level, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("webhook")
raw_log_path = os.getenv("WEBHOOK_RAW_LOG_PATH", "logs/webhook_events.ndjson")
noco_table_id = os.getenv("NOCO_TABLE_ID", "meme1qelf0xpktx")
redis_client: Redis | None = None
redis_url_in_use = ""

app = FastAPI(title="agenteCRM webhook", version="0.1.0")


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _pick_first_not_empty(*values: Any) -> Any:
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _digits_only(value: str | None) -> str:
    if not value:
        return ""
    return "".join(ch for ch in str(value) if ch.isdigit())


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    return text in {"1", "true", "yes", "y", "sim", "on"}


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _redis_key(suffix: str) -> str:
    prefix = (os.getenv("REDIS_KEY_PREFIX") or "agentecrm").strip()
    return f"{prefix}:{suffix}"


def _parse_redis_cli_to_url(cli_command: str) -> str:
    parts = shlex.split(cli_command)
    if not parts:
        return ""
    if parts[0] != "redis-cli":
        return ""

    host = ""
    port = "6379"
    username = ""
    password = ""
    use_tls = False

    idx = 1
    while idx < len(parts):
        token = parts[idx]
        next_value = parts[idx + 1] if idx + 1 < len(parts) else ""
        if token in {"-h", "--host"} and next_value:
            host = next_value
            idx += 2
            continue
        if token in {"-p", "--port"} and next_value:
            port = next_value
            idx += 2
            continue
        if token in {"--user", "-u"} and next_value and not next_value.startswith("redis://"):
            username = next_value
            idx += 2
            continue
        if token in {"--pass", "-a"} and next_value:
            password = next_value
            idx += 2
            continue
        if token in {"--tls", "--sni"}:
            use_tls = True
        idx += 1

    if not host:
        return ""

    scheme = "rediss" if use_tls else "redis"
    auth = ""
    if username and password:
        auth = f"{parse.quote(username)}:{parse.quote(password)}@"
    elif password:
        auth = f":{parse.quote(password)}@"
    elif username:
        auth = f"{parse.quote(username)}@"

    return f"{scheme}://{auth}{host}:{port}/0"


def _resolve_redis_url() -> str:
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    if redis_url.startswith(("redis://", "rediss://")):
        return redis_url

    cli_value = (os.getenv("CLI") or "").strip()
    if cli_value.startswith(("redis://", "rediss://")):
        return cli_value
    if cli_value.startswith("redis-cli"):
        parsed_url = _parse_redis_cli_to_url(cli_value)
        if parsed_url:
            return parsed_url

    host = (os.getenv("REDIS_HOST") or "").strip()
    port = (os.getenv("REDIS_PORT") or "6379").strip()
    db = (os.getenv("REDIS_DB") or "0").strip()
    username = (os.getenv("USER_REDIS") or os.getenv("REDIS_USERNAME") or "").strip()
    password = (os.getenv("REDIS_PASSWORD") or os.getenv("PASSWORD_REDIS") or "").strip()
    use_ssl = _to_bool(os.getenv("REDIS_SSL"))

    if not host:
        return ""

    scheme = "rediss" if use_ssl else "redis"
    auth = ""
    if username and password:
        auth = f"{parse.quote(username)}:{parse.quote(password)}@"
    elif password:
        auth = f":{parse.quote(password)}@"
    elif username:
        auth = f"{parse.quote(username)}@"

    return f"{scheme}://{auth}{host}:{port}/{db}"


def _with_rediss_scheme(url: str) -> str:
    if url.startswith("redis://"):
        return "rediss://" + url[len("redis://") :]
    return url


def _get_redis_client() -> Redis | None:
    global redis_client
    global redis_url_in_use
    if redis_client is not None:
        return redis_client

    connect_timeout = max(_to_int(os.getenv("REDIS_CONNECT_TIMEOUT_SECONDS"), default=3), 1)
    read_timeout = max(_to_int(os.getenv("REDIS_READ_TIMEOUT_SECONDS"), default=3), 1)

    host = (os.getenv("REDIS_HOST") or "").strip()
    port = _to_int(os.getenv("REDIS_PORT"), default=6379)
    db = _to_int(os.getenv("REDIS_DB"), default=0)
    username = (os.getenv("USER_REDIS") or os.getenv("REDIS_USERNAME") or "").strip()
    password = (os.getenv("REDIS_PASSWORD") or os.getenv("PASSWORD_REDIS") or "").strip()
    use_ssl = _to_bool(os.getenv("REDIS_SSL"))

    if host:
        try:
            candidate_client = Redis(
                host=host,
                port=port,
                db=db,
                username=username or None,
                password=password or None,
                ssl=use_ssl,
                decode_responses=True,
                socket_connect_timeout=connect_timeout,
                socket_timeout=read_timeout,
                retry_on_timeout=True,
            )
            candidate_client.ping()
            redis_client = candidate_client
            redis_url_in_use = f"host:{host}:{port}"
            logger.info("Conexao Redis estabelecida com sucesso.")
            return redis_client
        except Exception:
            logger.warning("Falha ao conectar no Redis com REDIS_HOST/PORT.")

    redis_url = _resolve_redis_url()
    if not redis_url:
        logger.error("Redis nao configurado. Defina REDIS_URL, CLI ou REDIS_HOST/PORT.")
        return None

    urls_to_try = [redis_url]
    rediss_variant = _with_rediss_scheme(redis_url)
    if rediss_variant != redis_url:
        urls_to_try.append(rediss_variant)

    for candidate_url in urls_to_try:
        try:
            candidate_client = Redis.from_url(
                candidate_url,
                decode_responses=True,
                socket_connect_timeout=connect_timeout,
                socket_timeout=read_timeout,
                retry_on_timeout=True,
            )
            candidate_client.ping()
            redis_client = candidate_client
            redis_url_in_use = candidate_url
            logger.info("Conexao Redis estabelecida com sucesso.")
            return redis_client
        except Exception:
            logger.warning("Falha ao conectar no Redis com URL candidata.")

    logger.error("Nao foi possivel conectar no Redis apos tentativas.")
    redis_client = None
    redis_url_in_use = ""
    return None


def _guess_mime_type(media_url: str | None, fallback: str | None = None) -> str:
    if fallback:
        return str(fallback)
    if not media_url:
        return "audio/ogg"
    guessed, _ = mimetypes.guess_type(media_url)
    return guessed or "audio/ogg"


def _reset_redis_client() -> None:
    global redis_client
    global redis_url_in_use
    try:
        if redis_client is not None:
            redis_client.close()
    except Exception:
        pass
    redis_client = None
    redis_url_in_use = ""


def _transcribe_audio_with_gemini(media_url: str, mime_type: str | None = None) -> str:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    model = (os.getenv("GEMINI_TRANSCRIBE_MODEL") or "gemini-2.5-flash").strip()
    prompt = (
        os.getenv("GEMINI_TRANSCRIBE_PROMPT")
        or "Transcreva este audio em portugues do Brasil, mantendo o texto limpo e sem comentarios extras."
    )

    if not api_key:
        logger.warning("GEMINI_API_KEY ausente; transcricao nao executada.")
        return ""
    if not media_url:
        return ""

    try:
        with urlrequest.urlopen(media_url, timeout=30) as resp:
            audio_bytes = resp.read()
    except Exception:
        logger.exception("Falha ao baixar audio para transcricao.")
        return ""

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {
                        "inline_data": {
                            "mime_type": _guess_mime_type(media_url, mime_type),
                            "data": base64.b64encode(audio_bytes).decode("ascii"),
                        }
                    },
                ]
            }
        ]
    }

    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        f"?key={parse.quote(api_key)}"
    )
    req = urlrequest.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(body)
    except Exception:
        logger.exception("Falha na chamada de transcricao Gemini.")
        return ""

    candidates = parsed.get("candidates", []) if isinstance(parsed, dict) else []
    if not candidates:
        return ""
    content = _as_dict(candidates[0].get("content"))
    parts = _as_list(content.get("parts"))
    texts = [str(part.get("text", "")).strip() for part in parts if isinstance(part, dict) and part.get("text") and not part.get("thought")]
    return "\n".join([t for t in texts if t]).strip()


def _generate_agent_reply_with_gemini(user_text: str, system_prompt: str, model_override: str | None = None) -> str:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    model = (model_override or os.getenv("GEMINI_AGENT_MODEL") or "gemini-2.5-flash").strip()
    if not api_key:
        logger.warning("GEMINI_API_KEY ausente; resposta de agente nao executada.")
        return ""

    payload = {
        "system_instruction": {
            "parts": [
                {
                    "text": system_prompt,
                }
            ]
        },
        "contents": [
            {
                "parts": [
                    {
                        "text": user_text,
                    }
                ]
            }
        ],
    }

    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        f"?key={parse.quote(api_key)}"
    )
    req = urlrequest.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(body)
    except Exception:
        logger.exception("Falha na chamada Gemini para resposta do agente.")
        return ""

    candidates = parsed.get("candidates", []) if isinstance(parsed, dict) else []
    if not candidates:
        return ""

    content = _as_dict(candidates[0].get("content"))
    parts = _as_list(content.get("parts"))
    texts = [str(part.get("text", "")).strip() for part in parts if isinstance(part, dict) and part.get("text") and not part.get("thought")]
    return "\n".join([t for t in texts if t]).strip()


def _send_to_n8n_agente_crm(numero: str, mensagem: str, instance_id: str, identity: dict) -> bool:
    return _send_to_n8n_agente(1, numero, mensagem, instance_id, identity)


def _send_to_n8n_medicao(numero: str, mensagem: str) -> bool:
    return _send_to_n8n_agente(2, numero, mensagem)


def _send_to_n8n_agente(agente: int, numero: str, mensagem: str, instance_id: str = "", identity: dict | None = None) -> bool:
    webhook_url = (os.getenv("N8N_MEDICAO_WEBHOOK_URL") or "").strip()
    timeout_seconds = max(_to_int(os.getenv("N8N_MEDICAO_TIMEOUT_SECONDS"), default=20), 3)

    if not webhook_url:
        logger.warning("N8N_MEDICAO_WEBHOOK_URL nao configurada.")
        return False

    payload: dict = {
        "mensagem": (mensagem or "").strip(),
        "numero": _digits_only(numero),
        "agente": agente,
    }
    if instance_id:
        payload["instance_id"] = instance_id.strip()
    if identity:
        payload["identity"] = {
            "id_user": str(identity.get("id_user") or "").strip(),
            "role": str(identity.get("role") or "").strip(),
            "nome": str(identity.get("nome") or "").strip(),
        }

    req = urlrequest.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            logger.info("Webhook n8n agente=%s acionado: status=%s body=%s", agente, resp.status, body)
            return 200 <= resp.status < 300
    except urlerror.HTTPError as exc:
        body = exc.read(500).decode("utf-8", errors="replace")
        logger.error("Erro HTTP ao acionar n8n agente=%s: status=%s body=%s", agente, exc.code, body)
        return False
    except Exception:
        logger.exception("Erro ao acionar webhook n8n agente=%s.", agente)
        return False


def _router_system_prompt() -> str:
    return (
        os.getenv("AGENT_ROUTER_SYSTEM_PROMPT")
        or "Voce e um roteador de atendimento. Classifique a intencao do usuario para escolher entre agenteCRM ou agenteMedicao."
    )


def _extract_json_from_text(text: str) -> dict:
    if not text:
        return {}

    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.replace("json", "", 1).strip()

    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        pass

    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    try:
        parsed = json.loads(raw[start : end + 1])
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _router_ai_decide_target_agent(incoming_text: str) -> int:
    use_router_ai = _to_bool(os.getenv("ROUTER_USE_AI", "true"))
    if not use_router_ai:
        return 0

    model = (os.getenv("GEMINI_ROUTER_MODEL") or os.getenv("GEMINI_AGENT_MODEL") or "gemini-2.5-flash").strip()
    prompt = (
        f"{_router_system_prompt()}\n"
        "Responda somente JSON puro no formato: "
        '{"target_agent":"agenteCRM|agenteMedicao|indefinido","confidence":0..1}. '
        "Nao inclua texto extra."
    )

    result_text = _generate_agent_reply_with_gemini(incoming_text, prompt, model_override=model)
    parsed = _extract_json_from_text(result_text)
    target = str(parsed.get("target_agent") or "").strip().lower()
    confidence = parsed.get("confidence")
    confidence_value = float(confidence) if isinstance(confidence, (int, float, str)) and str(confidence).strip() else 0.0

    if target in {"agentecrm", "crm"} and confidence_value >= 0.5:
        logger.info("Router AI decidiu agenteCRM (confidence=%.2f)", confidence_value)
        return 1
    if target in {"agentemedicao", "medicao"} and confidence_value >= 0.5:
        logger.info("Router AI decidiu agenteMedicao (confidence=%.2f)", confidence_value)
        return 2
    if result_text:
        logger.info("Router AI indefinido. Saida: %s", json.dumps(result_text, ensure_ascii=False))
    return 0


def _get_noco_contact(phone_number: str) -> dict | None:
    base_url = (os.getenv("URL_NOCO") or "").rstrip("/")
    token = os.getenv("TOKEN_NOCO", "")

    if not base_url or not token:
        logger.warning("Integracao NocoDB nao configurada: URL_NOCO ou TOKEN_NOCO ausente.")
        return None

    normalized_phone = _digits_only(phone_number)
    query = parse.urlencode({"where": f"(numero,eq,{normalized_phone})", "limit": "1"})
    endpoint = f"{base_url}/api/v2/tables/{noco_table_id}/records?{query}"

    req = urlrequest.Request(endpoint, headers={"xc-token": token}, method="GET")
    try:
        with urlrequest.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
    except urlerror.HTTPError as exc:
        body = exc.read(500).decode("utf-8", errors="replace")
        logger.error("Erro HTTP ao consultar NocoDB: status=%s body=%s", exc.code, body)
        return None
    except Exception:
        logger.exception("Erro ao consultar NocoDB.")
        return None

    records = data.get("list", []) if isinstance(data, dict) else []
    if not records:
        return None
    return records[0] if isinstance(records[0], dict) else None


def _update_noco_agente_atual(record_id: int, agente_atual: int) -> bool:
    base_url = (os.getenv("URL_NOCO") or "").rstrip("/")
    token = os.getenv("TOKEN_NOCO", "")

    if not base_url or not token:
        logger.warning("Nao foi possivel atualizar NocoDB: URL_NOCO ou TOKEN_NOCO ausente.")
        return False

    endpoint = f"{base_url}/api/v2/tables/{noco_table_id}/records"
    payload = {"Id": record_id, "agenteAtual": agente_atual}

    req = urlrequest.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"xc-token": token, "Content-Type": "application/json"},
        method="PATCH",
    )

    try:
        with urlrequest.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            logger.info("NocoDB atualizado: status=%s body=%s", resp.status, body)
            return 200 <= resp.status < 300
    except urlerror.HTTPError as exc:
        body = exc.read(500).decode("utf-8", errors="replace")
        logger.error("Erro HTTP ao atualizar NocoDB: status=%s body=%s", exc.code, body)
        return False
    except Exception:
        logger.exception("Erro ao atualizar coluna agenteAtual no NocoDB.")
        return False


def _send_denied_message(recipient: str, instance_id: str | None) -> None:
    api_token = os.getenv("TOKEN_ZAPSTER") or os.getenv("ZAPSTER_TOKEN")
    send_url = os.getenv("ZAPSTER_SEND_URL", "https://api.zapsterapi.com/v1/wa/messages")
    user_agent = os.getenv("ZAPSTER_USER_AGENT", "curl/8.7.1")
    sender_instance = instance_id or os.getenv("INSTANCE_ID", "")

    if not api_token or not sender_instance:
        logger.warning("Envio bloqueado: TOKEN_ZAPSTER/ZAPSTER_TOKEN ou INSTANCE_ID ausente.")
        return

    payload = {
        "recipient": _digits_only(recipient),
        "text": "Seu numero nao possui permissao para atendimento por este canal. Se precisar, fale com o suporte.",
        "instance_id": sender_instance,
    }

    body = json.dumps(payload).encode("utf-8")
    req = urlrequest.Request(
        send_url,
        data=body,
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": user_agent,
        },
        method="POST",
    )

    try:
        with urlrequest.urlopen(req, timeout=15) as resp:
            response_body = resp.read().decode("utf-8", errors="replace")
            logger.info("Mensagem de bloqueio enviada: status=%s body=%s", resp.status, response_body)
    except urlerror.HTTPError as exc:
        body = exc.read(500).decode("utf-8", errors="replace")
        logger.error("Erro HTTP ao enviar mensagem de bloqueio: status=%s body=%s", exc.code, body)
    except Exception:
        logger.exception("Erro ao enviar mensagem de bloqueio via Zapster API.")


def _send_text_message(recipient: str, text: str, instance_id: str | None) -> None:
    api_token = os.getenv("TOKEN_ZAPSTER") or os.getenv("ZAPSTER_TOKEN")
    send_url = os.getenv("ZAPSTER_SEND_URL", "https://api.zapsterapi.com/v1/wa/messages")
    user_agent = os.getenv("ZAPSTER_USER_AGENT", "curl/8.7.1")
    sender_instance = instance_id or os.getenv("INSTANCE_ID", "")

    if not api_token or not sender_instance:
        logger.warning("Envio bloqueado: TOKEN_ZAPSTER/ZAPSTER_TOKEN ou INSTANCE_ID ausente.")
        return

    payload = {
        "recipient": _digits_only(recipient),
        "text": text,
        "instance_id": sender_instance,
    }

    req = urlrequest.Request(
        send_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": user_agent,
        },
        method="POST",
    )

    try:
        with urlrequest.urlopen(req, timeout=15) as resp:
            response_body = resp.read().decode("utf-8", errors="replace")
            logger.info("Mensagem enviada: status=%s body=%s", resp.status, response_body)
    except urlerror.HTTPError as exc:
        body = exc.read(500).decode("utf-8", errors="replace")
        logger.error("Erro HTTP ao enviar mensagem: status=%s body=%s", exc.code, body)
    except Exception:
        logger.exception("Erro ao enviar mensagem via Zapster API.")


def _unsupported_media_text() -> str:
    return "Desculpe, no momento nao posso processar fotos ou documentos, apenas texto ou mensagem de audio."


def _buffer_message(normalized: dict) -> bool:
    try:
        client = _get_redis_client()
        if client is None:
            return False

        sender_phone = _digits_only(_as_dict(normalized.get("sender")).get("phone"))
        if not sender_phone:
            return False

        message = _as_dict(normalized.get("message"))
        message_id = str(message.get("id") or "")
        message_type = str(message.get("type") or "unknown").lower()
        instance_id = str(normalized.get("instance_id") or "")

        dedupe_key = _redis_key(f"dedupe:{message_id}")
        if message_id:
            inserted = client.set(dedupe_key, "1", nx=True, ex=86400)
            if not inserted:
                logger.info("Mensagem duplicada ignorada no buffer: %s", message_id)
                return True

        item = {
            "message_id": message_id,
            "message_type": message_type,
            "text": message.get("text"),
            "media_url": _as_dict(message.get("media")).get("url"),
            "mime_type": _as_dict(message.get("media")).get("mime_type"),
            "instance_id": instance_id,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }

        messages_key = _redis_key(f"buffer:{sender_phone}:messages")
        version_key = _redis_key(f"buffer:{sender_phone}:version")
        schedule_key = _redis_key("buffer:schedule")
        ttl_seconds = 3600

        version = int(client.incr(version_key))
        client.rpush(messages_key, json.dumps(item, ensure_ascii=False))
        client.expire(messages_key, ttl_seconds)
        client.expire(version_key, ttl_seconds)

        text_window = _to_int(os.getenv("BUFFER_TEXT_WINDOW_SECONDS"), default=8)
        audio_window = _to_int(os.getenv("BUFFER_AUDIO_WINDOW_SECONDS"), default=20)
        wait_seconds = audio_window if message_type in {"audio", "ptt", "voice"} else text_window
        due_at = int(time.time() + max(wait_seconds, 1))
        member = f"{sender_phone}:{version}"

        client.zadd(schedule_key, {member: due_at})
        client.expire(schedule_key, ttl_seconds)
        logger.info("Mensagem bufferizada: phone=%s type=%s version=%s due_in=%ss", sender_phone, message_type, version, wait_seconds)
        return True
    except Exception:
        logger.exception("Erro ao bufferizar mensagem no Redis.")
        _reset_redis_client()
        return False


def _flush_buffer_if_ready(phone: str, expected_version: int) -> bool:
    client = _get_redis_client()
    if client is None:
        return False

    phone = _digits_only(phone)
    if not phone:
        return False

    lock_key = _redis_key(f"buffer:{phone}:lock")
    schedule_key = _redis_key("buffer:schedule")
    member = f"{phone}:{expected_version}"
    lock_ttl = _to_int(os.getenv("BUFFER_LOCK_TTL_SECONDS"), default=30)
    lock_id = str(uuid.uuid4())

    if not client.set(lock_key, lock_id, nx=True, ex=max(lock_ttl, 5)):
        return False

    try:
        current_version = _to_int(client.get(_redis_key(f"buffer:{phone}:version")), default=0)
        if current_version != expected_version:
            client.zrem(schedule_key, member)
            return False

        messages_key = _redis_key(f"buffer:{phone}:messages")
        processing_key = _redis_key(f"buffer:{phone}:processing:{expected_version}:{uuid.uuid4().hex}")
        renamed = client.rename(messages_key, processing_key) if client.exists(messages_key) else False

        client.delete(_redis_key(f"buffer:{phone}:version"))
        client.zrem(schedule_key, member)

        if not renamed:
            return False

        raw_items = client.lrange(processing_key, 0, -1)
        client.delete(processing_key)
        if not raw_items:
            return False

        texts: list[str] = []
        instance_id = ""
        for raw in raw_items:
            try:
                item = json.loads(raw)
            except Exception:
                continue

            instance_id = str(item.get("instance_id") or instance_id)
            item_type = str(item.get("message_type") or "").lower()
            if item_type == "text":
                content = str(item.get("text") or "").strip()
                if content:
                    texts.append(content)
                continue

            if item_type in {"audio", "ptt", "voice"}:
                transcript = _transcribe_audio_with_gemini(str(item.get("media_url") or ""), item.get("mime_type"))
                if transcript:
                    texts.append(transcript)
                continue

        merged_text = "\n".join([t for t in texts if t]).strip()
        if not merged_text:
            logger.info("Buffer processado sem texto util: %s", phone)
            return True

        return_merged_text = _to_bool(os.getenv("BUFFER_RETURN_MERGED_TEXT", "false"))
        if return_merged_text:
            _send_text_message(phone, merged_text, instance_id)
            return True

        normalized = {
            "event_type": "message.received",
            "instance_id": instance_id,
            "sender": {"phone": phone},
            "message": {"type": "text", "text": merged_text, "id": f"buffer-{phone}-{expected_version}"},
        }
        _process_text_business_flow(normalized)
        return True
    except Exception:
        logger.exception("Falha ao flush do buffer para phone=%s version=%s", phone, expected_version)
        return False
    finally:
        current_lock = client.get(lock_key)
        if current_lock == lock_id:
            client.delete(lock_key)


def run_buffer_worker_forever() -> None:
    logger.info("Buffer worker iniciado.")
    poll_seconds = max(_to_int(os.getenv("BUFFER_WORKER_POLL_SECONDS"), default=1), 1)

    while True:
        client = _get_redis_client()
        if client is None:
            time.sleep(poll_seconds)
            continue

        try:
            schedule_key = _redis_key("buffer:schedule")
            now = int(time.time())
            due_members = client.zrangebyscore(schedule_key, 0, now, start=0, num=20)
            if not due_members:
                time.sleep(poll_seconds)
                continue

            for member in due_members:
                try:
                    phone, version_raw = member.rsplit(":", 1)
                    _flush_buffer_if_ready(phone, _to_int(version_raw, default=0))
                except Exception:
                    logger.exception("Erro ao processar item de agenda do buffer: %s", member)
        except Exception:
            logger.exception("Erro no loop do buffer worker.")
            _reset_redis_client()
            time.sleep(poll_seconds)


def _access_denied_text() -> str:
    return "Seu numero nao possui permissao para atendimento por este canal. Se precisar, fale com o suporte."


def _build_access_flags(contact: dict) -> dict:
    permissao = _to_bool(contact.get("permissao"))
    agente_crm = _to_bool(contact.get("agenteCRM"))
    agente_medicao = _to_bool(contact.get("agenteMedicao")) or _to_bool(contact.get("agenteMedica"))
    agente_atual = _to_int(contact.get("agenteAtual"), default=0)
    record_id = _to_int(contact.get("Id"), default=0)

    return {
        "permissao": permissao,
        "agente_crm": agente_crm,
        "agente_medicao": agente_medicao,
        "agente_atual": agente_atual,
        "record_id": record_id,
    }


def _build_contact_identity(contact: dict, sender_phone: str) -> dict:
    nome = _pick_first_not_empty(
        contact.get("nome"),
        contact.get("Nome"),
        contact.get("name"),
        contact.get("Name"),
    )
    return {
        "nome": str(nome or "").strip(),
        "id_user": str(
            _pick_first_not_empty(
                contact.get("id_user"),
                contact.get("idUser"),
                contact.get("user_id"),
                contact.get("id_owner"),
                contact.get("id_crm"),
            )
            or ""
        ).strip(),
        "role": str(contact.get("role") or "").strip().lower(),
        "numero": _digits_only(sender_phone),
    }


def _is_role_allowed_for_crm(role: str) -> bool:
    allowed_raw = os.getenv("CRM_ALLOWED_ROLES", "sales")
    allowed_roles = {item.strip().lower() for item in str(allowed_raw).split(",") if item.strip()}
    if not allowed_roles:
        allowed_roles = {"sales"}
    return str(role or "").strip().lower() in allowed_roles


def _is_identity_ready_for_crm(identity: dict) -> bool:
    return bool(identity.get("nome") and identity.get("id_user") and identity.get("role"))


def _resolve_single_allowed_agent(flags: dict) -> int:
    if flags["agente_crm"] and not flags["agente_medicao"]:
        return 1
    if flags["agente_medicao"] and not flags["agente_crm"]:
        return 2
    if flags["agente_crm"] and flags["agente_medicao"]:
        if flags["agente_atual"] in {1, 2}:
            return flags["agente_atual"]
        return 1
    return 0


def _router_question_text() -> str:
    return "Com qual agente voce quer falar: agenteCRM ou agenteMedicao?"


def _router_clarification_text() -> str:
    return "Sou o agenteRouter e cuido apenas do direcionamento. Me diga: agenteCRM ou agenteMedicao."


def _detect_router_target_agent(incoming_text: str) -> int:
    text = (incoming_text or "").strip().lower()
    compact = "".join(ch for ch in text if ch.isalnum())

    crm_markers = {
        "agentecrm",
        "crm",
        "agente1",
        "agente 1",
        "agenteum",
        "comercial",
    }
    medicao_markers = {
        "agentemedicao",
        "medicao",
        "agente2",
        "agente 2",
        "agentedois",
        "medir",
    }

    if any(m in text for m in crm_markers):
        return 1
    if any(m in text for m in medicao_markers):
        return 2
    return 0


def _handle_router_message(normalized: dict, contact: dict) -> None:
    sender_phone = _digits_only(_as_dict(normalized.get("sender")).get("phone"))
    instance_id = str(normalized.get("instance_id") or "")
    incoming_text = str(_as_dict(normalized.get("message")).get("text") or "").strip().lower()
    original_text = str(_as_dict(normalized.get("message")).get("text") or "").strip()
    flags = _build_access_flags(contact)
    identity = _build_contact_identity(contact, sender_phone)

    if not sender_phone:
        return

    if not flags["permissao"]:
        forced_agent = _resolve_single_allowed_agent(flags)
        if forced_agent == 0:
            _send_text_message(sender_phone, _access_denied_text(), instance_id)
            return

        if flags["record_id"] > 0 and flags["agente_atual"] != forced_agent:
            _update_noco_agente_atual(flags["record_id"], forced_agent)

        if forced_agent == 1:
            if not _is_identity_ready_for_crm(identity):
                _send_text_message(sender_phone, "Nao consegui validar seus dados de acesso no CRM. Fale com o administrador.", instance_id)
                return
            if not _is_role_allowed_for_crm(identity.get("role", "")):
                _send_text_message(sender_phone, "Seu perfil ainda nao esta habilitado para usar o agenteCRM.", instance_id)
                return
            sent = _send_to_n8n_agente_crm(sender_phone, original_text, instance_id, identity)
            if not sent:
                _send_text_message(sender_phone, "Nao consegui encaminhar para o agenteCRM agora. Tente novamente em instantes.", instance_id)
            return

        sent_to_n8n = _send_to_n8n_medicao(sender_phone, original_text)
        if not sent_to_n8n:
            _send_text_message(sender_phone, "Nao consegui encaminhar para o agenteMedicao agora. Tente novamente em instantes.", instance_id)
        return

    if incoming_text == "#sair":
        if flags["record_id"] > 0:
            _update_noco_agente_atual(flags["record_id"], 0)
        _send_text_message(sender_phone, _router_question_text(), instance_id)
        return

    agente_atual = flags["agente_atual"] if flags["agente_atual"] in {0, 1, 2} else 0
    if agente_atual == 0:
        target_agent = _router_ai_decide_target_agent(original_text)
        if target_agent == 0:
            target_agent = _detect_router_target_agent(incoming_text)
            if target_agent:
                logger.info("Router fallback por palavra-chave decidiu agente=%s", target_agent)
        if target_agent == 0:
            logger.info("Router sem decisao para texto: %s", original_text)
            _send_text_message(sender_phone, _router_clarification_text(), instance_id)
            return

        if target_agent == 1 and not flags["agente_crm"]:
            _send_text_message(sender_phone, "Seu acesso nao permite falar com o agenteCRM.", instance_id)
            return
        if target_agent == 2 and not flags["agente_medicao"]:
            _send_text_message(sender_phone, "Seu acesso nao permite falar com o agenteMedicao.", instance_id)
            return

        if flags["record_id"] > 0:
            _update_noco_agente_atual(flags["record_id"], target_agent)

        if target_agent == 1:
            _send_text_message(sender_phone, "Pronto, voce ja esta falando com o agenteCRM.", instance_id)
            return

        _send_text_message(sender_phone, "Pronto, voce ja esta falando com o agenteMedicao.", instance_id)
        return

    if agente_atual == 1:
        if not _is_identity_ready_for_crm(identity):
            _send_text_message(sender_phone, "Nao consegui validar seus dados de acesso no CRM. Fale com o administrador.", instance_id)
            return
        if not _is_role_allowed_for_crm(identity.get("role", "")):
            _send_text_message(sender_phone, "Seu perfil ainda nao esta habilitado para usar o agenteCRM.", instance_id)
            return
        sent = _send_to_n8n_agente_crm(sender_phone, original_text, instance_id, identity)
        if not sent:
            _send_text_message(sender_phone, "Nao consegui encaminhar para o agenteCRM agora. Tente novamente em instantes.", instance_id)
        return

    sent_to_n8n = _send_to_n8n_medicao(sender_phone, original_text)
    if not sent_to_n8n:
        _send_text_message(sender_phone, "Nao consegui encaminhar para o agenteMedicao agora. Tente novamente em instantes.", instance_id)


def _has_contact_access(contact: dict) -> bool:
    flags = _build_access_flags(contact)
    if flags["permissao"]:
        return True
    return flags["agente_crm"] or flags["agente_medicao"]


def _process_text_business_flow(normalized: dict) -> None:
    is_message_received = normalized.get("event_type") == "message.received"
    sender_phone = _digits_only(_as_dict(normalized.get("sender")).get("phone"))

    if not is_message_received or not sender_phone:
        return

    contact = _get_noco_contact(sender_phone)
    if contact is None:
        logger.info("Numero sem permissao no NocoDB: %s", sender_phone)
        _send_text_message(sender_phone, _access_denied_text(), str(normalized.get("instance_id") or ""))
        return

    permission_snapshot = {
        "numero": str(contact.get("numero", "")),
        "nome": _pick_first_not_empty(contact.get("nome"), contact.get("Nome"), contact.get("name"), contact.get("Name")),
        "id_user": _pick_first_not_empty(
            contact.get("id_user"),
            contact.get("idUser"),
            contact.get("user_id"),
            contact.get("id_owner"),
            contact.get("id_crm"),
        ),
        "role": contact.get("role"),
        "permissao": _to_bool(contact.get("permissao")),
        "agenteCRM": _to_bool(contact.get("agenteCRM")),
        "agenteMedicao": _to_bool(contact.get("agenteMedicao")) or _to_bool(contact.get("agenteMedica")),
        "agenteAtual": contact.get("agenteAtual"),
    }
    logger.info("Permissao NocoDB encontrada: %s", json.dumps(permission_snapshot, ensure_ascii=False))
    if not _has_contact_access(contact):
        logger.info("Contato sem permissoes ativas: %s", sender_phone)
        _send_text_message(sender_phone, _access_denied_text(), str(normalized.get("instance_id") or ""))
        return

    _handle_router_message(normalized, contact)


def _normalize_message(payload: dict, headers: dict) -> dict:
    data = _as_dict(payload.get("data"))
    content = _as_dict(data.get("content"))
    media_content = _as_dict(content.get("media"))
    media_metadata = _as_dict(media_content.get("metadata"))
    quoted = _as_dict(content.get("quoted"))
    sender = _as_dict(data.get("sender"))
    recipient = _as_dict(data.get("recipient"))
    context = _as_dict(data.get("context"))

    message_type = _pick_first_not_empty(
        data.get("type"),
        content.get("type"),
        payload.get("message_type"),
        "unknown",
    )

    text = _pick_first_not_empty(
        content.get("text"),
        content.get("caption"),
        content.get("body"),
    )

    media = {
        "url": _pick_first_not_empty(
            content.get("url"),
            content.get("media_url"),
            content.get("file_url"),
            content.get("document_url"),
            content.get("audio_url"),
            content.get("image_url"),
            content.get("video_url"),
            media_content.get("url"),
        ),
        "mime_type": _pick_first_not_empty(
            content.get("mime_type"),
            content.get("mimetype"),
            media_content.get("mime_type"),
            media_content.get("mimetype"),
            media_metadata.get("mimeType"),
            media_metadata.get("mimetype"),
        ),
        "file_name": _pick_first_not_empty(
            content.get("file_name"),
            content.get("filename"),
            content.get("title"),
            media_content.get("file_name"),
            media_content.get("filename"),
            media_metadata.get("fileName"),
            media_metadata.get("filename"),
        ),
        "size_bytes": _pick_first_not_empty(
            content.get("size"),
            content.get("file_size"),
            media_content.get("size"),
            media_content.get("file_size"),
            media_metadata.get("size"),
            media_metadata.get("fileSize"),
        ),
        "base64": _pick_first_not_empty(
            content.get("base64"),
            content.get("data"),
            media_content.get("base64"),
            media_content.get("data"),
        ),
        "duration_seconds": _pick_first_not_empty(
            content.get("duration"),
            content.get("seconds"),
            media_content.get("duration"),
            media_content.get("seconds"),
            media_metadata.get("duration"),
            media_metadata.get("seconds"),
        ),
        "is_voice_note": bool(
            _pick_first_not_empty(
                content.get("ptt"),
                content.get("voice"),
                media_content.get("ptt"),
                media_content.get("voice"),
                media_metadata.get("ptt"),
                media_metadata.get("voice"),
                False,
            )
        ),
    }

    mentioned = _as_list(content.get("mentions"))
    if not mentioned:
        mentioned = _as_list(content.get("mentioned"))
    mentioned_ids = []
    for item in mentioned:
        if isinstance(item, str):
            mentioned_ids.append(item)
            continue
        if isinstance(item, dict):
            mention_id = _pick_first_not_empty(item.get("id"), item.get("phone_number"), item.get("wa_id"))
            if mention_id:
                mentioned_ids.append(str(mention_id))

    normalized = {
        "provider": "unknown_whatsapp_api",
        "event_type": _pick_first_not_empty(payload.get("type"), "unknown_event"),
        "event_id": _pick_first_not_empty(payload.get("id"), headers.get("x-webhook-id"), "unknown_event_id"),
        "attempt": _pick_first_not_empty(headers.get("x-attempt-count"), "1"),
        "instance_id": _pick_first_not_empty(headers.get("x-instance-id"), payload.get("instance_id")),
        "instance_phone": _pick_first_not_empty(headers.get("x-instance-phonenumber"), payload.get("instance_phone")),
        "message": {
            "id": _pick_first_not_empty(data.get("id"), headers.get("x-message-id"), "unknown_message_id"),
            "type": str(message_type),
            "text": text,
            "sent_at": _pick_first_not_empty(data.get("sent_at"), payload.get("created_at")),
            "media": media,
        },
        "sender": {
            "id": _pick_first_not_empty(sender.get("id"), sender.get("phone_number")),
            "name": sender.get("name"),
            "phone": sender.get("phone_number"),
        },
        "recipient": {
            "id": _pick_first_not_empty(recipient.get("id"), recipient.get("phone_number")),
            "name": recipient.get("name"),
            "phone": recipient.get("phone_number"),
        },
        "context": {
            "quoted_message_id": _pick_first_not_empty(
                context.get("message_id"),
                context.get("quoted_message_id"),
                content.get("quoted_message_id"),
                quoted.get("id"),
            ),
            "quoted_type": quoted.get("type"),
            "quoted_text": _as_dict(quoted.get("content")).get("text"),
            "mentioned_ids": mentioned_ids,
        },
    }

    return normalized


def _extract_type_details(normalized: dict) -> dict:
    message = _as_dict(normalized.get("message"))
    media = _as_dict(message.get("media"))
    message_type = str(message.get("type", "unknown"))
    details: dict[str, Any] = {"message_type": message_type}

    if message_type == "text":
        details["text"] = message.get("text")
    elif message_type in {"image", "video"}:
        details["caption"] = message.get("text")
        details["media_url"] = media.get("url")
        details["mime_type"] = media.get("mime_type")
    elif message_type in {"audio", "ptt", "voice"}:
        details["media_url"] = media.get("url")
        details["mime_type"] = media.get("mime_type")
        details["duration_seconds"] = media.get("duration_seconds")
        details["is_voice_note"] = media.get("is_voice_note")
    elif message_type in {"document", "file", "pdf"}:
        details["file_name"] = media.get("file_name")
        details["media_url"] = media.get("url")
        details["mime_type"] = media.get("mime_type")
        details["size_bytes"] = media.get("size_bytes")
        details["has_base64"] = bool(media.get("base64"))
    elif message_type in {"location", "contact", "sticker", "reaction", "button", "interactive"}:
        details["text"] = message.get("text")
    else:
        details["text"] = message.get("text")
        details["media_url"] = media.get("url")

    context = _as_dict(normalized.get("context"))
    if context.get("quoted_message_id"):
        details["quoted_message_id"] = context.get("quoted_message_id")
    if context.get("mentioned_ids"):
        details["mentioned_ids"] = context.get("mentioned_ids")

    return details


def _persist_raw_event(payload: dict, headers: dict, normalized: dict) -> None:
    output_path = Path(raw_log_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "headers": headers,
        "payload": payload,
        "normalized": normalized,
    }
    with output_path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(record, ensure_ascii=False) + "\n")


@app.get("/health")
async def health() -> dict:
    return {
        "ok": True,
        "service": "webhook",
        "ts": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/debug/buffer/{phone}")
async def debug_buffer(phone: str, include_messages: bool = Query(default=False)) -> dict:
    client = _get_redis_client()
    normalized_phone = _digits_only(phone)
    if client is None:
        return {
            "ok": False,
            "error": "redis_not_connected",
            "phone": normalized_phone,
        }

    messages_key = _redis_key(f"buffer:{normalized_phone}:messages")
    version_key = _redis_key(f"buffer:{normalized_phone}:version")
    lock_key = _redis_key(f"buffer:{normalized_phone}:lock")
    schedule_key = _redis_key("buffer:schedule")

    version = _to_int(client.get(version_key), default=0)
    message_count = client.llen(messages_key)
    ttl_messages = client.ttl(messages_key)
    ttl_version = client.ttl(version_key)
    has_lock = bool(client.get(lock_key))
    schedule_items = client.zrange(schedule_key, 0, -1, withscores=True)
    phone_schedule = []
    for member, score in schedule_items:
        if member.startswith(f"{normalized_phone}:"):
            phone_schedule.append({"member": member, "due_at": int(score)})

    response = {
        "ok": True,
        "phone": normalized_phone,
        "version": version,
        "message_count": message_count,
        "has_lock": has_lock,
        "ttl_messages": ttl_messages,
        "ttl_version": ttl_version,
        "schedule": phone_schedule,
    }

    if include_messages:
        raw_items = client.lrange(messages_key, 0, -1)
        parsed_items = []
        for raw in raw_items:
            try:
                parsed_items.append(json.loads(raw))
            except Exception:
                parsed_items.append({"raw": raw})
        response["messages"] = parsed_items

    return response


@app.get("/webhook")
async def webhook_verify(request: Request) -> dict:
    verify_token = os.getenv("WEBHOOK_VERIFY_TOKEN", "")
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")

    if mode and token:
        if mode == "subscribe" and token == verify_token:
            logger.info("Webhook verificado com sucesso.")
            return {"challenge": challenge}
        logger.warning("Falha na verificacao do webhook: token invalido.")
        raise HTTPException(status_code=403, detail="invalid verify token")

    return {"ok": True, "message": "webhook endpoint ativo"}


@app.post("/webhook")
async def webhook_receive(request: Request) -> dict:
    raw_body = await request.body()
    headers = dict(request.headers)

    logger.info("===== WEBHOOK EVENT START =====")
    logger.info("Headers: %s", json.dumps(headers, ensure_ascii=False))

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        logger.info("Payload RAW invalido: %s", raw_body.decode("utf-8", errors="replace"))
        logger.exception("Erro ao fazer parse do payload JSON")
        logger.info("===== WEBHOOK EVENT END =====")
        return {"received": True}

    try:
        logger.info("Payload JSON: %s", json.dumps(payload, ensure_ascii=False))
        normalized = _normalize_message(payload, headers)
        details = _extract_type_details(normalized)
        _persist_raw_event(payload, headers, normalized)

        logger.info("Normalized Event: %s", json.dumps(normalized, ensure_ascii=False))
        logger.info("Type Details: %s", json.dumps(details, ensure_ascii=False))

        is_message_received = normalized.get("event_type") == "message.received"
        sender_phone = _digits_only(_as_dict(normalized.get("sender")).get("phone"))
        message_type = str(_as_dict(normalized.get("message")).get("type") or "").lower()

        if is_message_received and sender_phone:
            if message_type in {"text", "audio", "ptt", "voice"}:
                buffered = _buffer_message(normalized)
                if not buffered:
                    logger.warning("Falha ao bufferizar; seguindo processamento direto.")
                    _process_text_business_flow(normalized)
            elif message_type in {"image", "video", "file", "document", "pdf"}:
                _send_text_message(sender_phone, _unsupported_media_text(), str(normalized.get("instance_id") or ""))
    except Exception:
        logger.exception("Erro durante processamento do webhook")

    logger.info("===== WEBHOOK EVENT END =====")
    return {"received": True}
