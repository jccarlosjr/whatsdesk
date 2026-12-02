class ValidatorsService:
    @staticmethod
    def validate_media_file(file_size: int, content_type: str) -> str:
        """
        Validate the media file size and content type based on the Meta limits.
        Return the media category (image, video, audio, document) if valid, otherwise raise a ValueError.
        """
        if not content_type:
            raise ValueError("Content type (MIME type) is required.")

        content_type_clean = content_type.split(";")[0].strip().lower()

        if content_type_clean in ("image/jpeg", "image/png"):
            category = "image"
            max_size = 5 * 1024 * 1024  # 5 MB
        elif content_type_clean in (
            "audio/aac",
            "audio/mp4",
            "audio/mpeg",
            "audio/amr",
            "audio/ogg",
            "audio/webm",
        ):
            category = "audio"
            max_size = 16 * 1024 * 1024  # 16 MB
        elif content_type_clean in ("video/mp4", "video/3gpp"):
            category = "video"
            max_size = 16 * 1024 * 1024  # 16 MB
        else:
            category = "document"
            max_size = 100 * 1024 * 1024  # 100 MB

        if file_size > max_size:
            raise ValueError(
                f"The file size exceeds the maximum allowed for {category} files. "
                f"Maximum size allowed: {max_size / (1024 * 1024):.1f} MB."
                f"The provided file size is {file_size / (1024 * 1024):.1f} MB."
            )

        return category
