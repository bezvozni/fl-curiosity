"""Related gigs named on a gig page: the seller's other gigs and "more services".

A related gig without a URL keeps its native id and url=None; no slug is invented.
"""

from ...model import ParseError
from ..urls import gig_url, seller_of_gig
from .discovery import DiscoveryResult, Followup, Gig, decode, native_id, unique_gigs


def parse_related(body, url):
    url = gig_url(url)
    data = decode(body, url)
    overview = data.get("overview")
    if not isinstance(overview, dict) or not isinstance(overview.get("gig"), dict):
        raise ParseError("discovery_unknown_gig_schema")
    own_id = native_id(overview["gig"].get("id"))
    gigs, followups, recognized = [], [], False
    other = data.get("otherGigs")
    if other is not None:
        if not isinstance(other, dict) or not isinstance(other.get("gigIds"), list):
            raise ParseError("discovery_unknown_other_gigs_schema")
        recognized = True
        for index, value in enumerate(other["gigIds"]):
            identity = native_id(value)
            if identity != own_id:
                gigs.append(Gig(None, identity, evidence=f"otherGigs.gigIds[{index}]"))
        if gigs:
            # The seller profile lists the same gigs with their URLs.
            followups.append(Followup("seller", seller_of_gig(url)))
    more = data.get("moreServices")
    if more is not None:
        if not isinstance(more, dict) or not isinstance(
            more.get("otherNestedSubCategoryGigs"), list
        ):
            raise ParseError("discovery_unknown_more_services_schema")
        recognized = True
        for index, row in enumerate(more["otherNestedSubCategoryGigs"]):
            if not isinstance(row, dict):
                raise ParseError("discovery_unknown_related_gig_schema")
            identity = native_id(row.get("gig_id", row.get("id")))
            address = row.get("gig_url", row.get("url"))
            target = gig_url(address) if address is not None else None
            if identity != own_id:
                gigs.append(
                    Gig(
                        target,
                        identity,
                        evidence=f"moreServices.otherNestedSubCategoryGigs[{index}]",
                    )
                )
    if not recognized:
        raise ParseError("discovery_related_blocks_missing")
    return DiscoveryResult(
        "related",
        url,
        unique_gigs(gigs),
        tuple(followups),
        "unknown",
        (
            "Only explicit otherGigs and moreServices references in this document.",
            "A missing URL stays null; runs may resolve native IDs from the seller shot.",
        ),
    )
