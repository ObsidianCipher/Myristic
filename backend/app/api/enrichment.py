from fastapi import APIRouter, Depends

from app.deps import get_enrichment_service
from app.services.enrichment_service import EnrichmentService

router = APIRouter(prefix="/enrichment", tags=["enrichment"])


@router.get("/status")
def enrichment_status(svc: EnrichmentService = Depends(get_enrichment_service)):
    """Counts, plate-verification outcomes (with reasons) and enrichment latency."""
    return svc.status()
