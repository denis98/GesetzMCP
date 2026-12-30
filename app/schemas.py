# app/schemas.py
from pydantic import BaseModel, Field
from typing import List, Optional

class TextPayload(BaseModel):
    text: str = Field(..., description="Text, der in einen Vektor umgewandelt werden soll")

class AddVectorRequest(BaseModel):
    id: str = Field(..., description="Eindeutige ID des Dokuments")
    text: str = Field(..., description="Text, aus dem ein Vektor erzeugt wird")
    metadata: Optional[dict] = Field(default_factory=dict, description="Zusätzliche Metadaten")

class SearchRequest(BaseModel):
    text: str = Field(..., description="Abfrage‑Text")
    top_k: int = Field(5, ge=1, le=100, description="Wie viele ähnliche Ergebnisse zurückgeben")
    metadata_filter: Optional[dict] = Field(None, description="Optionales Filter‑Dictionary")

class SearchResultItem(BaseModel):
    id: str
    distance: float
    metadata: Optional[dict] = None

class SearchResponse(BaseModel):
    results: List[SearchResultItem]