import aioboto3
from django.conf import settings

from typing import Any


class StorageService:
    @staticmethod
    def build_media_storage_key(*parts) -> str:
        """
        Build a storage key for media files by joining the provided parts with slashes.
        """
        safe_parts = []
        for p in parts:
            safe_parts.append(p.strip("/"))
        return "/".join(safe_parts)

class S3Storage:
    def __init__(self) -> None:
        self.session = aioboto3.Session()
        self.bucket_name = settings.S3_BUCKET_MEDIA

    def _get_client(self) -> Any:
        """
        Get an S3 client using the aioboto3 session.
        """
        return self.session.client(
            "s3",
            endpoint_url=settings.S3_ENDPOINT_URL,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            region_name=settings.S3_REGION,
        )

    async def ensure_bucket_exists(self) -> None:
        """
        Ensure that the S3 bucket exists. If it does not exist, create it.
        """
        async with self._get_client() as s3:
            try:
                await s3.head_bucket(Bucket=self.bucket_name)
            except Exception:
                try: 
                    await s3.create_bucket(Bucket=self.bucket_name)
                except Exception as e:
                    raise Exception(f"Failed to create bucket {self.bucket_name}: {str(e)}")

    async def upload_file(
            self, file_data: bytes, storage_key: str, mime_type: str
    ) -> None:
        """
        Byte async upload to S3 bucket
        """
        async with self._get_client() as s3:
            try:
                await s3.put_object(
                    Bucket=self.bucket_name,
                    Key=storage_key,
                    Body=file_data,
                    ContentType=mime_type,
                )
            except Exception as e:
                raise Exception(f"Failed to upload file to S3 {self.bucket_name}: {str(e)}")

    async def download_file(self, storage_key:str) -> tuple[bytes, str | None]:
        """
        Download the complete object from the bucket (suited for small audio and image)
        """
        async with self._get_client() as s3:
            try:
                resp = await s3.get_object(Bucket=self.bucket_name, Key=storage_key)
                body = await resp["Body"].read()
                content_type = resp.get("ContentType")
                return body, content_type
            except Exception as e:
                raise Exception(f"Failed to download file from S3 {self.bucket_name}: {str(e)}")

    async def generate_presigned_url(
            self, storage_key: str, expires_in: int | None = None
    ) -> str:
        """
        Generate a temporary presigned url for direct and safe download from MinIO/S3.
        """
        if expires_in is None:
            expires_in = settings.S3_PRESIGNED_URL_EXPIRE_SECONDS
        async with self._get_client() as s3:
            try:
                url = await s3.generate_presigned_url(
                    ClientMethod="get_object",
                    Params={"Bucket": self.bucket_name, "Key": storage_key},
                    ExpiresIn=expires_in,
                )
                return url
            except Exception as e:
                raise Exception(f"Failed to generate presigned url {self.bucket_name}: {str(e)}")

    async def delete_prefix(self, prefix: str) -> int:
        """
        Remove all objects from the bucket
        """
        normalized = prefix.strip("/")
        if not normalized:
            raise ValueError("Prefixo de storage inválido.")
        list_prefix = f"{normalized}/"
        deleted = 0
        async with self._get_client() as s3:
            continuation: str | None = None
            while True:
                kwargs: dict[str, str | int] = {
                    "Bucket": self.bucket_name,
                    "Prefix": list_prefix,
                }
                if continuation:
                    kwargs["ContinuationToken"] = continuation
                resp = await s3.list_objects_v2(**kwargs)
                objects = [{"Key": obj["Key"]} for obj in resp.get("Contents") or []]
                if objects:
                    await s3.delete_objects(
                        Bucket=self.bucket_name,
                        Delete={"Objects": objects, "Quiet": True},
                    )
                    deleted += len(objects)
                if not resp.get("IsTruncated"):
                    break
                continuation = resp.get("NextContinuationToken")
                if not continuation:
                    break
        return deleted

# Singleton to prevent recreate aioboto3.Session each request
_storage_instance: "S3Storage | None" = None

def get_storage() -> "S3Storage":
    """
    Return the S3Storage singleton instance.
    """
    global _storage_instance
    if _storage_instance is None:
        _storage_instance = S3Storage()
    return _storage_instance
