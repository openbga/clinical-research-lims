"""Client organizations the laboratory serves, and the people the laboratory deals with there.

A client portal account is an accounts.User whose `client` points here (clients.portal scopes
everything such an account reads). Staff management pages are in clients.views; changes go
through clients.services so each one is audited.
"""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F
from django.db.models.functions import Upper
from django.utils.translation import gettext_lazy as _


class OrganizationType(models.TextChoices):
    """What kind of client an organization is: general categories of the organizations that send
    work to a clinical research laboratory."""

    PHYSICIAN_PRACTICE = "physician_practice", _("Physician or specialty practice")
    CLINIC = "clinic", _("Clinic or health center")
    SURGERY_CENTER = "surgery_center", _("Ambulatory surgery center")
    HOSPITAL = "hospital", _("Hospital or health system")
    REFERRING_LAB = "referring_lab", _("Referring laboratory")
    RESEARCH = "research", _("Research or academic institution")
    PUBLIC_HEALTH = "public_health", _("Public health or government agency")
    INTERNAL = "internal", _("Internal department")
    OTHER = "other", _("Other")


class Responsibility(models.TextChoices):
    """What a contact deals with. They route work; they are not a record of legal authority to
    receive results, which stays in the laboratory's procedures and source systems."""

    ORDERING = "ordering", _("Ordering and requisitions")
    RESULTS = "results", _("Results and reports")
    BILLING = "billing", _("Billing")
    LOGISTICS = "logistics", _("Supplies, couriers and shipping")
    QUALITY = "quality", _("Quality")
    TECHNICAL = "technical", _("Technical")
    GENERAL = "general", _("General")


class Client(models.Model):
    name = models.CharField(max_length=160)
    organization_type = models.CharField(
        max_length=20, blank=True, choices=OrganizationType.choices
    )
    specialty = models.CharField(
        max_length=80,
        blank=True,
        help_text=_(
            "The clinical specialty the organization mainly sends work for, if one: "
            "dermatology, gastroenterology, urology, women's health."
        ),
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
        verbose_name="parent organization",
        help_text=_("A health system, practice group or network this organization belongs to."),
    )
    account_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="owned_clients",
        help_text=_("The laboratory staff member who looks after the relationship."),
    )
    account_number = models.CharField(
        "Account code",
        max_length=40,
        blank=True,
        help_text=_("The laboratory's short code for this client. Unique when given."),
    )
    email = models.EmailField(
        "General email", blank=True, help_text=_("The organization's shared address, if any.")
    )
    phone = models.CharField("Main phone", max_length=40, blank=True)
    address_line1 = models.CharField("Street address", max_length=160, blank=True)
    address_line2 = models.CharField("Suite, building or PO box", max_length=160, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.CharField("State, province or region", max_length=80, blank=True)
    postal_code = models.CharField("Postal code", max_length=20, blank=True)
    country = models.CharField(max_length=80, blank=True)
    notes = models.TextField(blank=True, help_text=_("Internal notes. Not shown to the client."))
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        verbose_name = "client organization"
        constraints = [
            models.UniqueConstraint(
                fields=["account_number"],
                condition=~models.Q(account_number=""),
                name="client_account_number",
                violation_error_message=_(
                    "Another client organization already uses this account code."
                ),
            ),
            models.CheckConstraint(
                condition=~models.Q(parent=models.F("pk")),
                name="client_not_own_parent",
                violation_error_message=_("An organization cannot be its own parent."),
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def address_lines(self):
        """Mailing address as display lines; empty when no part is recorded."""
        locality = " ".join(
            part
            for part in (
                f"{self.city}," if self.city and self.region else self.city,
                self.region,
                self.postal_code,
            )
            if part
        )
        return [
            line
            for line in (self.address_line1, self.address_line2, locality, self.country)
            if line
        ]


class ClientContact(models.Model):
    """A person at a client organization the laboratory deals with. A contact is a record the
    laboratory keeps; it is not a sign-in account (portal accounts are accounts.User)."""

    # The free-text field stores a canonical value for suggestions and literal text for Other.
    ROLE_LABELS = {
        "Primary contact": _("Primary contact"),
        "Billing": _("Billing"),
        "Results and reports": _("Results and reports"),
        "Ordering and requisitions": _("Ordering and requisitions"),
        "Technical or quality": _("Technical or quality"),
    }

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="contacts")
    name = models.CharField(max_length=160)
    role = models.CharField(
        max_length=80, blank=True, help_text=_("What the laboratory contacts this person about.")
    )
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    responsibilities = ArrayField(
        models.CharField(max_length=20, choices=Responsibility.choices),
        default=list,
        blank=True,
        help_text=_(
            "What this person deals with. Used to route work; not a record of authority to "
            "receive results."
        ),
    )
    sites = models.ManyToManyField(
        "ClientSite",
        blank=True,
        related_name="contacts",
        verbose_name="sites served",
        help_text=_("No sites means the whole organization."),
    )
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-is_active", "name", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(email="") | ~models.Q(phone=""),
                name="client_contact_reachable",
                violation_error_message=_("Give an email address or a phone number."),
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.client})"

    def get_role_display(self):
        return self.ROLE_LABELS.get(self.role, self.role)

    def get_responsibilities_display(self):
        labels = dict(Responsibility.choices)
        return [labels.get(code, code) for code in self.responsibilities]


class ClientSite(models.Model):
    """A place a client organization works from or the laboratory serves: a practice office or
    clinic, a hospital or one of its departments, a surgery center, a laboratory, a specimen
    collection site. Portal access can be narrowed to sites. Deactivated, never deleted."""

    class Kind(models.TextChoices):
        OFFICE = "office", _("Practice office or clinic")
        HOSPITAL = "hospital", _("Hospital or hospital department")
        SURGERY_CENTER = "surgery_center", _("Surgery center")
        LABORATORY = "laboratory", _("Laboratory")
        COLLECTION_SITE = "collection_site", _("Specimen collection site")
        ADMINISTRATIVE = "administrative", _("Administrative or billing office")
        OTHER = "other", _("Other")

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="sites")
    code = models.CharField(
        "Site code",
        max_length=40,
        blank=True,
        help_text=_(
            "The laboratory's short code for this site. Unique within the organization when given."
        ),
    )
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.OFFICE)
    address_line1 = models.CharField("Street address", max_length=160, blank=True)
    address_line2 = models.CharField("Suite, building or PO box", max_length=160, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.CharField("State, province or region", max_length=80, blank=True)
    postal_code = models.CharField("Postal code", max_length=20, blank=True)
    country = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    instructions = models.TextField(
        blank=True, help_text=_("Internal instructions. Not shown to the client.")
    )
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["client", "-is_active", "name", "pk"]
        verbose_name = "client site"
        constraints = [
            models.UniqueConstraint(
                F("client"),
                Upper("code"),
                condition=~models.Q(code=""),
                name="client_site_code",
                violation_error_message=_(
                    "Another site of this organization already uses this code."
                ),
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.client})"


class PortalAccess(models.Model):
    """A portal account's grant for all sites in its organization or for listed sites.

    Without a current grant the account retains the organization directory and contacts
    serving the whole organization. Research records require current access to the active
    study site, including manifests the account declared. The contact and sites must belong
    to the account's organization (clients.services.set_portal_access).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="portal_access"
    )
    # The organization this access was granted for. The access applies only while it is still the
    # account's organization (applies_to): an account moved to another organization by any path,
    # even one that bypasses clients.services, keeps no grant from the old one.
    client = models.ForeignKey(
        Client,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="portal_accesses",
        verbose_name="granted for",
    )
    contact = models.ForeignKey(
        ClientContact,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="portal_accesses",
        verbose_name="linked contact",
    )
    whole_organization = models.BooleanField(default=False)
    sites = models.ManyToManyField(ClientSite, blank=True, related_name="portal_accesses")
    # At this instant by the database clock, current_access stops granting any site access.
    # None keeps the scope in force until changed (clients.services.set_portal_access).
    ends_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        verbose_name = "portal access"
        verbose_name_plural = "portal access"

    def __str__(self):
        return f"Portal access of {self.user}"

    def applies_to(self, user):
        """Whether this access is the account's current grant: same account, same organization."""
        return (
            self.user_id == user.pk
            and user.client_id is not None
            and self.client_id == user.client_id
        )
