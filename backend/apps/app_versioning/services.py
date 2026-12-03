from django.db import transaction

from .models import AppVersionPolicy, AppVersionPolicyChange


def policy_snapshot(policy):
    if policy is None:
        return None
    return {
        "app": policy.app,
        "platform": policy.platform,
        "latest_release": str(policy.latest_release_id),
        "recommended_release": str(policy.recommended_release_id),
        "minimum_supported_release": str(policy.minimum_supported_release_id),
        "update_message": policy.update_message,
    }


@transaction.atomic
def save_policy(*, values, user):
    scope = {"app": values["app"], "platform": values["platform"]}
    policy = AppVersionPolicy.objects.select_for_update().filter(**scope).first()
    created = policy is None
    previous_values = policy_snapshot(policy)
    if policy is None:
        policy = AppVersionPolicy(**scope)
    for field in ("latest_release", "recommended_release", "minimum_supported_release", "update_message"):
        if field in values:
            setattr(policy, field, values[field])
    policy.updated_by = user
    policy.full_clean()
    policy.save()
    AppVersionPolicyChange.objects.create(
        policy=policy,
        changed_by=user,
        previous_values=previous_values,
        new_values=policy_snapshot(policy),
    )
    return policy, created
