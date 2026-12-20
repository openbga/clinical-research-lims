"""Editing surface metadata for progressive enhancement, never authorization policy."""

import re
from dataclasses import dataclass
from functools import cache

from django.urls import URLResolver, get_resolver

# Dedicated editing pages only. Record pages with inline actions remain record pages.
FORM_SURFACES = {
    "retention-record": "lg",
    "instruction-record": "lg",
    "instruct-withdrawal": "lg",
    "decline-withdrawal": "lg",
    "retained-pack": "lg",
    "retained-dispatch": "lg",
    "retained-cancel": "lg",
    "retained-receipt": "lg",
    "retained-resolve": "lg",
    "disposition-execute": "lg",
    "portal-withdrawal": "lg",
    "portal-dispatch": "lg",
    "portal-answer": "lg",
    "study-create": "lg",
    "study-enable-lab-kits": "lg",
    "study-site-add": "lg",
    "study-site-change": "lg",
    "study-member-add": "lg",
    "study-member-change": "lg",
    "study-alert-limit-record": "lg",
    "study-alert-limit-correct": "lg",
    "alert-record": "lg",
    "study-range-record": "lg",
    "study-range-correct": "lg",
    "study-site-results-show": "lg",
    "study-site-results-hide": "lg",
    "study-site-results-add": "lg",
    "study-site-results-remove": "lg",
    "study-masking-protect": "lg",
    "study-masking-grant": "lg",
    "study-masking-revoke": "lg",
    "protocol-amend": "lg",
    "protocol-edit": "lg",
    "protocol-publish": "lg",
    "plan-add": "lg",
    "plan-edit": "lg",
    "plan-remove": "lg",
    "requirement-add": "lg",
    "requirement-test-add": "lg",
    "requirement-edit": "lg",
    "requirement-move": "lg",
    "requirement-remove": "lg",
    "participant-create": "lg",
    "visit-create": "lg",
    "visit-status": "lg",
    "specimen-dispatch": "lg",
    "specimen-correct-arrival": "lg",
    "specimen-receive": "lg",
    "specimen-missing": "lg",
    "specimen-unexpected": "lg",
    "specimen-aliquot": "lg",
    "specimen-custody": "lg",
    "specimen-store": "lg",
    "specimen-take-out": "lg",
    "kit-definition-create": "lg",
    "kit-component-add": "lg",
    "kit-definition-approve": "lg",
    "kit-definition-retire": "lg",
    "kit-minimum": "lg",
    "kit-decline": "lg",
    "kit-fulfil": "lg",
    "portal-kit-discard": "lg",
    "portal-kit-request": "lg",
    "kit-send": "lg",
    "kit-resolve": "lg",
    "portal-kit-confirm": "lg",
    "kit-assemble": "lg",
    "kit-material-create": "lg",
    "kit-material-correct": "lg",
    "kit-lot-receive": "lg",
    "kit-lot-correct": "lg",
    "kit-stock-adjust": "lg",
    "kit-status-change": "lg",
    "storage-unit-create": "lg",
    "storage-unit-retire": "lg",
    "storage-box-create": "lg",
    "storage-box-retire": "lg",
    "discrepancy-assign": "lg",
    "discrepancy-resolve": "lg",
    "result-entry": "lg",
    "result-review": "lg",
    "result-request-entry": "lg",
    "result-request-repeat": "lg",
    "result-request-review": "lg",
    "result-request-close": "lg",
    "result-request-reopen": "lg",
    "transfer-specification": "lg",
    "transfer-handoff": "lg",
    "transfer-prior-delivery": "lg",
    "transfer-response": "lg",
    "transfer-compare": "lg",
    "transfer-edc-compare": "lg",
    "transfer-review": "lg",
    "transfer-void": "lg",
    "clients:client-create": "lg",
    "clients:client-edit": "lg",
    "clients:contact-create": "lg",
    "clients:contact-edit": "lg",
    "clients:site-create": "lg",
    "clients:site-edit": "lg",
    "clients:portal-access-edit": "lg",
    "announcement-create": "lg",
    "announcement-edit": "lg",
    "lab-profile-edit": "lg",
    "lab-logo-edit": "lg",
    "lab-certificate-create": "lg",
    "lab-certificate-edit": "lg",
    "lab-contact-edit": "lg",
    "session-limits-edit": "lg",
    "second-factor-edit": "lg",
    "reveal-confirmation-edit": "lg",
    "release-signing-edit": "lg",
}


@dataclass(frozen=True)
class FormSurface:
    size: str


def surface_for_request(request):
    """Return presentation metadata for an already resolved request."""
    match = getattr(request, "resolver_match", None)
    size = FORM_SURFACES.get(match.view_name) if match is not None else None
    return FormSurface(size) if size else None


@cache
def form_route_patterns():
    """Return JavaScript-compatible path regexes from Django's canonical routes.

    The current application's converters use regex syntax shared by Python and JS.
    Remove Python's named-group spelling and end anchor before exposing the patterns.
    Callers match URL.pathname, without its query string or fragment.
    """
    result = []

    def visit(resolver, prefix="", namespaces=()):
        for route in resolver.url_patterns:
            regex = route.pattern.regex.pattern.removeprefix("^")
            if isinstance(route, URLResolver):
                child_namespaces = namespaces + ((route.namespace,) if route.namespace else ())
                visit(route, prefix + regex, child_namespaces)
                continue
            name = ":".join((*namespaces, route.name)) if route.name else ""
            if name not in FORM_SURFACES:
                continue
            pattern = re.sub(r"\(\?P<[^>]+>", "(?:", prefix + regex)
            pattern = pattern.replace(r"\Z", "$")
            if not pattern.endswith("$"):
                pattern += "$"
            result.append({"pattern": "^/" + pattern, "size": FORM_SURFACES[name]})

    visit(get_resolver())
    return result
