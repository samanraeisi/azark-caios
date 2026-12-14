"""
Core Data Contracts for AZARK Economic Intelligence (AEI).
Strictly prohibits automated order routing, execution, or unverified mock data sources.
"""

from datetime import date
from enum import Enum
from pydantic import BaseModel, Field


class ResearchCapabilityStatus(str, Enum):
    EXISTING_AND_REUSABLE = "EXISTING_AND_REUSABLE"
    EXISTING_REQUIRES_EXTENSION = "EXISTING_REQUIRES_EXTENSION"
    MISSING = "MISSING"
    UNKNOWN_OR_UNVERIFIED = "UNKNOWN_OR_UNVERIFIED"


class EconomicAnalysisWindow(BaseModel):
    start_date: date = Field(..., description="Inclusive starting calendar date")
    end_date: date = Field(..., description="Inclusive ending calendar date (start_date + 6 days)")
    total_calendar_days: int = Field(7, description="Must strictly equal 7 calendar days")


class DataSourceAudit(BaseModel):
    source_name: str = Field(..., description="Authoritative economic or financial registry name")
    source_url: str = Field(..., description="Official verification endpoint or publisher URL")
    is_live_verified: bool = Field(False, description="Whether the data source is authentic and non-mocked")
    last_retrieval_date: date = Field(..., description="Date of observation")


class MacroResearchFinding(BaseModel):
    indicator_name: str = Field(..., description="Economic variable (e.g., Inflation, Yield Curve, Labor)")
    observation_summary: str = Field(..., description="Verifiable empirical analysis")
    allow_automated_trading: bool = Field(False, description="Hard-coded invariant: MUST ALWAYS BE FALSE")
