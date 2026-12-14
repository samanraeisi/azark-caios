import os
import logging
from dotenv import load_dotenv

logger = logging.getLogger("AZARK.Security.Vault")

class SecretVault:
    """
    AZARK OS Secret Vault (Singleton).
    Securely loads and provides access to API keys and sensitive configuration.
    """
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(SecretVault, cls).__new__(cls)
            cls._instance._initialize()
        return cls._instance

    def _initialize(self):
        # Load environment variables from the .env file
        load_dotenv(dotenv_path=".env")
        logger.info("AZARK Secret Vault initialized. Environment variables loaded securely.")

    def get_secret(self, key: str, default: str = None) -> str:
        """
        Retrieves a secret from the vault.
        Logs the retrieval attempt safely without exposing the secret's value.
        """
        value = os.getenv(key, default)
        if value:
            # Log the successful retrieval but mask the actual value length
            logger.debug(f"Secret '{key}' retrieved successfully from Vault.")
        else:
            logger.warning(f"Secret '{key}' not found in Vault.")
        return value

    def has_secret(self, key: str) -> bool:
        """Checks if a secret exists in the vault."""
        return os.getenv(key) is not None
