"""Transactional e-mails (Resend): one module per subject, one shared design. User-facing texts are in French.

Each mail has a pure `*_mail(...)` function that builds it, and a `send_*` function that addresses it."""
from .common import (  # noqa: F401
  deliver, _recipient, _get_user_email, _get_admin_emails,
)
from .downloads import (  # noqa: F401
  video_ready_mail, video_failed_mail, video_cancelled_mail, send_video_ready, send_video_failed,
  send_video_cancelled,
)
from .clipper import (  # noqa: F401
  _analysis_link, moments_ready_mail, analysis_failed_mail, send_clipper_moments_ready,
  send_clipper_analysis_failed,
)
from .admin_alerts import (  # noqa: F401
  proxy_down_mail, budget_cap_mail, budget_warning_mail, ai_billing_mail, storage_mail,
  send_pi_circuit_breaker_alert, send_budget_cap_alert, send_budget_warning_alert, _ai_provider,
  send_ai_billing_alert, send_storage_alert,
)
from .montage import (  # noqa: F401
  montage_batch_mail, send_montage_batch_report,
)
from .retention import (  # noqa: F401
  expiry_notice_mail, eviction_mail, overage_mail, send_render_expiry_notice, send_render_eviction_notice,
  send_storage_overage_notice,
)
