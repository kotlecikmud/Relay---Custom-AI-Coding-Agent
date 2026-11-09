from pathlib import Path
import re
from typing import List, Optional
from cryptography.fernet import Fernet
import base64
import hashlib
from backend.config.settings import settings

# Dangerous shell commands or system destinations
FORBIDDEN_COMMAND_PATTERNS = [
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?[a-zA-Z]*\s+/(?:\s|$|\*)",
    r"\brm\s+-[a-zA-Z]*f[a-zA-Z]*r?[a-zA-Z]*\s+/(?:\s|$|\*)",
    r"\bmkfs\b",
    r"\bdd\b\s+if=",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;",  # fork bomb
    r"\bshutdown\b",
    r"\breboot\b",
    r"\binit\s+[06]\b",
]

class SecurityManager:
    def __init__(self, secret_key: Optional[str] = None):
        key = secret_key or settings.secret_key
        # Ensure 32 url-safe base64-encoded bytes for Fernet
        derived_key = hashlib.sha256(key.encode()).digest()
        self.fernet = Fernet(base64.urlsafe_b64encode(derived_key))

    def encrypt_secret(self, secret: str) -> str:
        if not secret:
            return ""
        return self.fernet.encrypt(secret.encode()).decode()

    def decrypt_secret(self, encrypted_secret: str) -> str:
        if not encrypted_secret:
            return ""
        return self.fernet.decrypt(encrypted_secret.encode()).decode()

    @staticmethod
    def validate_workspace_path(workspace_path: Path, target_path: str | Path) -> Path:
        """
        Ensures target_path resolves strictly within workspace_path,
        preventing directory traversal, and specifically disallows access to DPC/.
        """
        workspace_resolved = Path(workspace_path).resolve()
        
        # If relative, join with workspace
        target = Path(target_path)
        if not target.is_absolute():
            resolved = (workspace_resolved / target).resolve()
        else:
            resolved = target.resolve()

        # Check traversal
        try:
            resolved.relative_to(workspace_resolved)
        except ValueError:
            raise PermissionError(f"Access denied: Path '{target_path}' is outside authorized workspace '{workspace_path}'.")

        # Explicit protection for DPC directory (whether it exists on disk or not)
        dpc_resolved = (settings.base_dir / "DPC").resolve()
        try:
            resolved.relative_to(dpc_resolved)
            raise PermissionError("Access denied: Modification or access to 'DPC/' is strictly forbidden.")
        except ValueError:
            pass

        # Also check if any component in relative or resolved path is named DPC
        parts = resolved.parts
        if "DPC" in parts:
            raise PermissionError("Access denied: Modification or access to 'DPC/' is strictly forbidden.")

        return resolved

    @staticmethod
    def validate_command(command: str) -> bool:
        """
        Validates terminal commands against forbidden destructive patterns.
        """
        for pattern in FORBIDDEN_COMMAND_PATTERNS:
            if re.search(pattern, command, re.IGNORECASE):
                return False
        return True

    @staticmethod
    def scrub_secrets(text: str, secrets: List[str]) -> str:
        """
        Scans text and scrubs known secrets/tokens before logging or outputting.
        """
        scrubbed = text
        for secret in secrets:
            if secret and len(secret) > 4:
                scrubbed = scrubbed.replace(secret, "[REDACTED_SECRET]")
        return scrubbed

security_manager = SecurityManager()
