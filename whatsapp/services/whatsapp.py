from typing import Any, cast
import uuid
import httpx
from app.settings import WHATSAPP_API_VERSION, WHATSAPP_GRAPH_BASE_URL
from ..exceptions import (
    WhatsappValidationError,
    WhatsApp24hWindowExpiredError,
    WhatsAppInvalidNumberError,
    WhatsAppRateLimitError,
)

from collections.abc import Callable

from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

_AUDIO_EXTENSIONS = (".mp3", ".m4a", ".aac", ".amr", ".ogg")
_VIDEO_EXTENSIONS = (".mp4", ".3gp")
_UNSUPPORTED_LABELS = {
    "button": "Button",
    "edit": "Message Edited",
    "errors": "Message Error",
    "gif": "GIF",
    "group_invite": "Group Invite",
    "hsm": "Template",
    "image": "Image not supported",
    "interactive": "Interactive Response",
    "keep_in_chat": "Message Kept",
    "link_preview": "Link",
    "list": "List",
    "location": "Location",
    "media_placeholder": "Unavailable Media",
    "order": "Order",
    "pin": "Fixed Message",
    "poll_creation": "Poll",
    "poll_update": "Poll Update",
    "product": "Product",
    "reaction": "Reaction",
}

class WhatsappMedia:

    @staticmethod
    def clean_mime(value: object) -> str:
        if not isinstance(value, str):
            return ""
        return value.split(";", 1)[0].strip().lower()

    @staticmethod
    def is_voice_mime(mime_type: str | None) -> bool:
        """
        Meta only accepts voice notes OGG with Opus codec.
        """
        return WhatsappMedia.clean_mime(mime_type) == "audio/ogg"

    @staticmethod
    def classify_playable_media(mime_type: str | None, filename: str | None = None) -> str | None:
        """
        Audio or video playable .
        """
        mime = WhatsappMedia.clean_mime(mime_type)
        if mime.startswith("audio/"):
            return "audio"
        if mime.startswith("video/"):
            return "video"
        name = filename.lower().strip() if isinstance(filename, str) else ""
        if any(name.endswith(ext) for ext in _AUDIO_EXTENSIONS):
            return "audio"
        if any(name.endswith(ext) for ext in _VIDEO_EXTENSIONS):
            return "video"
        return None

    @staticmethod
    def _as_dict(value: object) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _nested_text(bucket: object, *keys: str) -> str:
        data = WhatsappMedia._as_dict(bucket)
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _media_caption(content: dict[str, Any], *buckets: str) -> str:
        for key in buckets:
            caption = WhatsappMedia._nested_text(content.get(key), "caption")
            if caption:
                return caption
        return WhatsappMedia._nested_text(content, "caption")

    @staticmethod
    def inbound_display_text(message_type: str, content: Any) -> str:
        """
        Short text for preview, quote and flow when the message is not pure text.
        """
        payload = content if isinstance(content, dict) else {}
        msg_type = message_type or ""

        if msg_type == "unsupported":
            errors = payload.get("errors")
            if isinstance(errors, list):
                for error in errors:
                    if isinstance(error, dict) and error.get("code") == 131060:
                        return "Message unavailable at the moment"
            subtype = WhatsappMedia._nested_text(payload.get("unsupported"), "type")
            return _UNSUPPORTED_LABELS.get(subtype, "Unsupported Message")

        if msg_type == "contacts":
            cards = payload.get("contats")
            if isinstance(cards, list):
                for card in cards:
                    if not isinstance(card, dict):
                        continue
                    formatted = WhatsappMedia._nested_text(card.get("name"), "formatted_name", "first_name")
                    if formatted:
                        return formatted
                    phones = card.get("phones")
                    if isinstance(phones, list):
                        for phone in phones:
                            number = WhatsappMedia._nested_text(phone, "phone")
                            if number:
                                return number
            return "Contato"

        if msg_type == "location":
            location = payload.get("location")
            label = WhatsappMedia._nested_text(location, "name", "address")
            return label or "Localização"

        if msg_type == "interactive":
            interactive = payload.get("interactive")
            for key in ("button_reply", "list_reply", "product"):
                title = WhatsappMedia._nested_text(WhatsappMedia._as_dict(interactive).get(key), "title")
                if title:
                    return title
            return "Resposta"

        if msg_type == "order":
            text = WhatsappMedia._nested_text(payload.get("order"), "text")
            return text or "Pedido"

        if msg_type == "system":
            body = WhatsappMedia._nested_text(payload.get("system"), "body")
            return body or "Aviso do sistema"

        if msg_type == "document":
            document = WhatsappMedia._as_dict(payload.get("document"))
            filename = document.get("filename") if isinstance(document.get("filename"), str) else ""
            if not filename and isinstance(payload.get("filename"), str):
                filename = payload["filename"]
            mime = document.get("mime_type") if isinstance(document.get("mime_type"), str) else payload.get("mime_type")
            kind = WhatsappMedia.classify_playable_media(mime if isinstance(mime, str) else None, filename)
            caption = WhatsappMedia._media_caption(payload, "document")
            if caption:
                return caption
            if kind == "audio":
                return f"Áudio {filename}".strip() if filename else "Áudio"
            if kind == "video":
                return f"Vídeo {filename}".strip() if filename else "Vídeo"
            return filename or "Documento"

        if msg_type == "image":
            return WhatsappMedia._media_caption(payload, "image") or "Foto"
        if msg_type == "audio":
            return WhatsappMedia._media_caption(payload, "audio") or "Áudio"
        if msg_type == "video":
            return WhatsappMedia._media_caption(payload, "video") or "Vídeo"
        if msg_type == "sticker":
            return "Figurinha"

        return ""

    @staticmethod
    def _uuid_or_none(value: object) -> uuid.UUID | None:
        if not value:
            return None
        try:
            return uuid.UUID(str(value))
        except (TypeError, ValueError):
            return None


class RetryPolicy:
    @staticmethod
    def network(
        exception_filter: Callable[[BaseException], bool] | None = None,
        attempts: int = 3,
        multiplier: int = 1,
        min_wait: int = 1,
        max_wait: int = 10,
    ):
        return retry(
            retry=retry_if_exception(
                exception_filter or RetryPolicy.is_temporary_network_error
            ),
            stop=stop_after_attempt(attempts),
            wait=wait_exponential(
                multiplier=multiplier,
                min=min_wait,
                max=max_wait,
            ),
            reraise=True,
        )

    @staticmethod
    def is_temporary_network_error(exception: BaseException) -> bool:
        """
        Return True if it is a temporary network exception (such as 5xx or rate limits)
        """
        if isinstance(exception, httpx.TimeoutException) or isinstance(
            exception, httpx.NetworkError
        ):
            return True
        if isinstance(exception, httpx.HTTPStatusError):
            return (
                exception.response.status_code == 429
                or exception.response.status_code >= 500
            )
        return False


_http_client: httpx.AsyncClient | None = None


def get_http_client():
    """
    Return the httpx.AsyncClient singleton pool.
    Reduce the I/O latency reusing active TCP/TLS connections.
    """
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=30.0)
    return _http_client

async def close_http_client() -> None:
    """
    Close the pool connection when finish the app/worker.
    """
    global _http_client
    if _http_client is not None:
        await _http_client.aclose()
        _http_client = None


class WhatsappClient:
    def __init__(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        api_version: str | None = None,
        graph_base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.phone_number_id = phone_number_id
        self.access_token = access_token
        self.api_version = api_version or WHATSAPP_API_VERSION
        self.graph_base_url = graph_base_url or WHATSAPP_GRAPH_BASE_URL
        self.base_url = (
            f"{self.graph_base_url}/{self.api_version}/{self.phone_number_id}"
        )
        self._client = client or get_http_client()

    @classmethod
    def from_settings(cls):
        from django.conf import settings

        return cls(
            phone_number_id=settings.WHATSAPP_PHONE_NUMBER_ID,
            access_token=settings.WHATSAPP_ACCESS_TOKEN,
            api_version=settings.WHATSAPP_API_VERSION,
            graph_base_url=settings.WHATSAPP_GRAPH_BASE_URL,
        )

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

    def _media_url(self, media_id: str) -> str:
        return f"{self.graph_base_url}/{self.api_version}/{media_id}"

    def _handle_error_response(self, response: httpx.Response) -> None:
        """
        Analyze the body response from Meta Graph API in case of error 4xx and raise exceptions
        """
        try:
            error_data = response.json().get("error", {})
        except Exception as e:
            error_data = {}
            raise Exception(f"Meta API error body unreadable. Status: {response.status_code} Error: {str(e)}")

        error_code = error_data.get("code")
        error_msg = error_data.get("message", "Meta API Unknown error")
        
        if error_code == 131056:
            raise WhatsAppRateLimitError(error_msg)
        elif error_code == 131047:
            raise WhatsApp24hWindowExpiredError(error_msg)
        elif error_code == 131026:
            raise WhatsAppInvalidNumberError(error_msg)
        elif error_code in {100, 131008, 132000, 132001, 132005, 132007, 132012, 132015, 132016}:
            # Param invalid / template / variables
            raise WhatsappValidationError(error_msg)
        elif response.status_code == 400:
            raise WhatsappValidationError(error_msg)

        # Throw default httpx exception for retry if it is a status error
        response.raise_for_status()

    @RetryPolicy.network()
    async def send_text(
        self,
        to: str,
        body: str,
        *,
        context_message_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Send a simple text message by WhatsApp Cloud API
        """
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"body": body},
        }
        if context_message_id:
            payload["context"] = {"message_id": context_message_id}

        try:
            response = await self._client.post(
                f"{self.base_url}/messages",
                json=payload,
                headers=self._headers,
                timeout=10.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            return cast(dict[str, Any], response.json())
        except httpx.HTTPStatusError as e:
            raise Exception(f"Send text http error: {str(e)}")

    @RetryPolicy.network()
    async def send_template(
        self,
        to: str,
        template_name: str,
        language_code: str,
        components: list[dict[str, Any]] | None = None,
        biz_opaque_callback_data: str | None = None,
    ) -> dict[str, Any]:
        """
        Send a Meta template (HSM).
        """
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language_code},
                "components": components or [],
            },
        }
        if biz_opaque_callback_data:
            payload["biz_opaque_callback_data"] = biz_opaque_callback_data

        try:
            response = await self._client.post(
                f"{self.base_url}/messages",
                json=payload,
                headers=self._headers,
                timeout=10.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            return cast(dict[str, Any], response.json())
        except httpx.HTTPStatusError as e:
            raise Exception(f"Stend template http errro: {str(e)}")

    @RetryPolicy.network()
    async def get_media_metadata(self, media_id: str) -> dict[str, Any]:
        """
        Get the metadata from a media file (Temp url, type, size, hash)
        """
        url = self._media_url(media_id)
        try:
            response = await self._client.get(
                url,
                headers=self._headers,
                timeout=10.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            return cast(dict[str, Any], response.json())
        except httpx.HTTPStatusError as e:
            raise Exception(
                f"Get media metadata http error. Media ID: {media_id}.\n Error: {str(e)}"
            )

    @RetryPolicy.network()
    async def download_media_bytes(self, download_url: str) -> bytes:
        """
        Download media bytes from Meta's CDN using the temporary url.
        The token has to be sent on the auth header.
        """
        headers = {"Authorization": f"Bearer {self.access_token}"}
        try:
            response = await self._client.get(
                download_url,
                headers=headers,
                timeout=30.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            return response.content
        except httpx.HTTPStatusError as e:
            raise Exception(f"Download media bytes http error. {str(e)}")
            
    async def fetch_contact_profile(self, wa_id: str) -> dict[str, str | None]:
        """
        Search public metadate from the contact at Meta (best-effort).
        Name and photo may not be available at every waba account.
        """
        result: dict[str, str | None] = {
            "profile_name": None,
            "profile_pic_url": None,
        }
        try:
            response = await self._client.get(
                f"{self.base_url}/contacts",
                params={"blocking": "wait", "contacts": wa_id.lstrip("+")},
                headers=self._headers,
                timeout=10.0,
            )
            if response.status_code >= 400:
                raise Exception(f"Fetch contact profile not available. {wa_id}. {response.status_code}")

            payload = response.json()
            entries: list[Any]
            if isinstance(payload, list):
                entries = payload
            else:
                entries = payload.get("data") or payload.get("contacts") or []
            if not entries:
                return result

            entry = entries[0]
            profile = entry.get("profile") or {}
            result["profile_name"] = profile.get("name") or entry.get("name")
            result["profile_pic_url"] = (
                profile.get("picture")
                or profile.get("profile_pic")
                or entry.get("profile_pic_url")
            )
        except httpx.HTTPError as e:
            raise Exception(f"Fetch contact profile http error. {str(e)}")
        return result

    @RetryPolicy.network()
    async def upload_media(
        self, filename: str, file_bytes: bytes, content_type: str
    ) -> str:
        """
        Send a media file to Meta server.
        Return a media_id.
        """
        headers = {"Authorization": f"Bearer {self.access_token}"}
        url = f"{self.base_url}/media"
        files = {"file": (filename, file_bytes, content_type)}
        data = {"messaging_product": "whatsapp"}

        try:
            response = await self._client.post(
                url,
                files=files,
                data=data,
                headers=headers,
                timeout=30.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            res_data = response.json()
            return cast(str, res_data["id"])
        except httpx.HTTPStatusError as e:
            raise Exception(f"Upload media http error. {filename}\n Error: {str(e)}")

    async def upload_template_sample(
        self,
        *,
        meta_app_id: str,
        filename: str,
        file_bytes: bytes,
        content_type: str,
    ) -> str:
        """
        Post a sample header from the Resumable Upload API and returns the header_handle.
        """
        session = await self._client.post(
            f"{self.graph_base_url}/{self.api_version}/{meta_app_id}/uploads",
            params={
                "file_name": filename,
                "file_length": len(file_bytes),
                "file_type": content_type,
            },
            headers={"Authorization": f"Bearer {self.access_token}"},
            timeout=30.0,
        )
        if session.status_code >= 400:
            self._handle_error_response(session)
        session_id = str(session.json().get("id") or "").strip()
        if not session_id:
            raise WhatsappValidationError("Meta did not open the sample upload session.")

        uploaded = await self._client.post(
            f"{self.graph_base_url}/{self.api_version}/{session_id}",
            content=file_bytes,
            headers={
                "Authorization": f"OAuth {self.access_token}",
                "file_offset": "0",
                "Content-Type": "application/octet-stream",
            },
            timeout=120.0,
        )
        if uploaded.status_code >= 400:
            self._handle_error_response(uploaded)
        handle = str(uploaded.json().get("h") or "").strip()
        if not handle:
            raise WhatsappValidationError("Meta did not return the sample identifier.")
        return handle

    @RetryPolicy.network()
    async def send_media(
        self,
        to: str,
        media_id: str,
        media_type: str,
        filename: str | None = None,
        *,
        context_message_id: str | None = None,
        mime_type: str | None = None,
    ) -> dict[str, Any]:
        """
        Sends a media message containing a reference to the media_id.
        """
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": media_type,
            media_type: {"id": media_id},
        }
        if context_message_id:
            payload["context"] = {"message_id": context_message_id}
        # Construct the media dict separately to avoid type errors in the subscript.
        media_payload: dict[str, Any] = {"id": media_id}
        if media_type == "document" and filename:
            media_payload["filename"] = filename
        if media_type == "audio" and WhatsappMedia.is_voice_mime(mime_type):
            # Voice note functionality is only available for OGG Opus, MP3, M4A, AAC, and AMR.
            # They come out as regular audio, without the flag voice.
            media_payload["voice"] = True
        payload[media_type] = media_payload

        try:
            response = await self._client.post(
                f"{self.base_url}/messages",
                json=payload,
                headers=self._headers,
                timeout=10.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            return cast(dict[str, Any], response.json())
        except httpx.HTTPStatusError as e:
            raise Exception(f"Send media http error. {media_type}\nError: {str(e)}")

    @RetryPolicy.network()
    async def send_reaction(
        self,
        to: str,
        message_id: str,
        emoji: str,
    ) -> dict[str, Any]:
        """
        Applies or removes (empty emoji) a reaction to a message received from the user.
        """
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "reaction",
            "reaction": {
                "message_id": message_id,
                "emoji": emoji,
            },
        }

        try:
            response = await self._client.post(
                f"{self.base_url}/messages",
                json=payload,
                headers=self._headers,
                timeout=10.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            return cast(dict[str, Any], response.json())
        except httpx.HTTPStatusError as e:
            raise Exception(f"Send reaction http error. {str(e)}")

    @RetryPolicy.network()
    async def get_whatsapp_business_account_id(self) -> str | None:
        """
        Resolves the WABA ID associated with the configured phone_number_id.
        """
        response = await self._client.get(
            f"{self.graph_base_url}/{self.api_version}/{self.phone_number_id}",
            params={"fields": "whatsapp_business_account"},
            headers=self._headers,
            timeout=10.0,
        )
        if response.status_code >= 400:
            self._handle_error_response(response)
        payload = response.json()
        waba = payload.get("whatsapp_business_account") or {}
        waba_id = waba.get("id")
        return str(waba_id) if waba_id else None

    async def list_business_phone_numbers(
        self, business_account_id: str
    ) -> list[dict[str, Any]]:
        """Lists the numbers of a WABA (GET /{WABA_ID}/phone_numbers)."""
        url: str | None = (
            f"{self.graph_base_url}/{self.api_version}/{business_account_id}/phone_numbers"
        )
        params: dict[str, Any] | None = {"fields": "id,display_phone_number,verified_name"}
        numbers: list[dict[str, Any]] = []
        while url:
            response = await self._client.get(
                url,
                params=params,
                headers=self._headers,
                timeout=15.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            payload = response.json()
            numbers.extend(payload.get("data") or [])
            url = (payload.get("paging") or {}).get("next")
            params = None
        return numbers

    @RetryPolicy.network()
    async def list_message_templates(
        self,
        business_account_id: str,
    ) -> list[dict[str, Any]]:
        """
        Lists all HSM templates registered in Meta for the specified WABA.
        """
        fields = "id,name,language,status,category,components"
        url: str | None = (
            f"{self.graph_base_url}/{self.api_version}/{business_account_id}/message_templates"
        )
        params: dict[str, Any] | None = {"limit": 100, "fields": fields}
        templates: list[dict[str, Any]] = []

        while url:
            response = await self._client.get(
                url,
                params=params,
                headers=self._headers,
                timeout=15.0,
            )
            if response.status_code >= 400:
                self._handle_error_response(response)
            payload = response.json()
            templates.extend(payload.get("data") or [])
            url = (payload.get("paging") or {}).get("next")
            params = None

        return templates

    @RetryPolicy.network()
    async def health_check(self) -> dict[str, Any]:
        """
        Check connectivity with Meta using the configured phone_number_id..
        """
        response = await self._client.get(
            f"{self.graph_base_url}/{self.api_version}/{self.phone_number_id}",
            headers=self._headers,
            timeout=10.0,
        )
        if response.status_code >= 400:
            self._handle_error_response(response)
        return cast(dict[str, Any], response.json())




