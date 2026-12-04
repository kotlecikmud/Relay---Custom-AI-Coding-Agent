import json
import logging
from typing import Dict, List, Optional
from sqlalchemy.orm import Session
from backend.database.models import SystemSetting

logger = logging.getLogger(__name__)

DEFAULT_ALLOWED_COMMANDS = ["git"]
DEFAULT_CONTROLLED_COMMANDS: List[str] = []

class PermissionManager:
    """
    Manages global command execution permissions across all projects.
    - allowed: list of command types executable autonomously without approval
    - controlled: list of command types that explicitly require user approval
    - unknown command types default to requiring user approval.
    """
    SETTING_KEY = "global_command_permissions"

    @classmethod
    def get_permissions(cls, db: Session) -> Dict[str, List[str]]:
        rec = db.query(SystemSetting).filter(SystemSetting.key == cls.SETTING_KEY).first()
        if not rec or not rec.value:
            return {
                "allowed": list(DEFAULT_ALLOWED_COMMANDS),
                "controlled": list(DEFAULT_CONTROLLED_COMMANDS),
            }
        try:
            data = json.loads(rec.value)
            allowed = [cmd.strip().lower() for cmd in data.get("allowed", []) if cmd.strip()]
            controlled = [cmd.strip().lower() for cmd in data.get("controlled", []) if cmd.strip()]
            return {"allowed": allowed, "controlled": controlled}
        except Exception as e:
            logger.error("Failed to parse global command permissions setting: %s", e)
            return {
                "allowed": list(DEFAULT_ALLOWED_COMMANDS),
                "controlled": list(DEFAULT_CONTROLLED_COMMANDS),
            }

    @classmethod
    def update_permissions(cls, db: Session, allowed: List[str], controlled: List[str]) -> Dict[str, List[str]]:
        # Normalize: strip, lowercase, unique preserving order
        norm_allowed = []
        for a in allowed:
            clean = a.strip().lower()
            if clean and clean not in norm_allowed:
                norm_allowed.append(clean)

        norm_controlled = []
        for c in controlled:
            clean = c.strip().lower()
            if clean and clean not in norm_controlled and clean not in norm_allowed:
                norm_controlled.append(clean)

        payload = {"allowed": norm_allowed, "controlled": norm_controlled}
        rec = db.query(SystemSetting).filter(SystemSetting.key == cls.SETTING_KEY).first()
        if not rec:
            rec = SystemSetting(key=cls.SETTING_KEY, value=json.dumps(payload))
            db.add(rec)
        else:
            rec.value = json.dumps(payload)
        db.commit()
        return payload

    @classmethod
    def check_command_permission(cls, db: Session, command_type: str) -> str:
        """
        Returns 'allowed' if autonomous execution is permitted,
        otherwise 'requires_approval' (if controlled or unknown).
        """
        perms = cls.get_permissions(db)
        cmd = command_type.strip().lower()
        if cmd in perms["allowed"]:
            return "allowed"
        return "requires_approval"

permission_manager = PermissionManager()
