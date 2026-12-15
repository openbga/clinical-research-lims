"""Browser-wide presentation choice, available before sign-in as well as after it."""

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST


@never_cache
@require_POST
def choose(request):
    code = request.POST.get("language")
    if code not in dict(settings.LANGUAGES):
        return HttpResponseBadRequest()
    if request.POST.get("stay") == "1":
        # The current tab decides whether it can safely reload after the cookie is set.
        response = HttpResponse(status=204)
    else:
        target = request.POST.get("next", "/")
        if (
            not target.startswith("/")
            or target.startswith("//")
            or not url_has_allowed_host_and_scheme(target, allowed_hosts=set())
        ):
            target = "/"
        response = HttpResponseRedirect(target)
    response.set_cookie(
        settings.LANGUAGE_COOKIE_NAME,
        code,
        max_age=settings.LANGUAGE_COOKIE_AGE,
        path=settings.LANGUAGE_COOKIE_PATH,
        domain=settings.LANGUAGE_COOKIE_DOMAIN,
        secure=settings.LANGUAGE_COOKIE_SECURE,
        httponly=settings.LANGUAGE_COOKIE_HTTPONLY,
        samesite=settings.LANGUAGE_COOKIE_SAMESITE,
    )
    return response
