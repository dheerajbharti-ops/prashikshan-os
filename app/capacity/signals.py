"""Dated history of qualified domains (`QualificationChange`), written on every change to
`InstructorProfile.qualified_domains`, whichever screen, import or command made it."""
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils import timezone

from .models import InstructorProfile, QualificationChange


@receiver(m2m_changed, sender=InstructorProfile.qualified_domains.through)
def record_qualification_change(sender, instance, action, reverse, pk_set, **kwargs):
    if reverse or action not in ("post_add", "post_remove", "pre_clear"):
        return
    if action == "pre_clear":
        pk_set, kind = set(instance.qualified_domains.values_list("pk", flat=True)), QualificationChange.Kind.REMOVED
    else:
        kind = QualificationChange.Kind.GAINED if action == "post_add" else QualificationChange.Kind.REMOVED
    if kind == QualificationChange.Kind.GAINED and not QualificationChange.objects.filter(user_id=instance.user_id).exists():
        # A person's first domains (a new profile, an import, the first setup) are where their
        # history starts, not something gained.
        kind = QualificationChange.Kind.BASELINE
    today = timezone.localdate()
    QualificationChange.objects.bulk_create([
        QualificationChange(user_id=instance.user_id, domain_id=pk, kind=kind, on=today) for pk in pk_set or ()
    ])
