"""Transactional e-mails (Resend), one module per subject. User-facing texts are in French."""
from .common import (  # noqa: F401
  deliver, _TMPL_DIR, _load_template, _recipient, _get_user_email, _get_admin_emails, _fmt_duration, _fmt_size,
  _clipper_wrap, _fmt_date_fr,
)
from .downloads import (  # noqa: F401
  send_video_ready, send_video_failed, send_video_cancelled,
)
from .clipper import (  # noqa: F401
  _analysis_link, send_clipper_moments_ready, send_clipper_analysis_failed,
)
from .admin_alerts import (  # noqa: F401
  send_pi_circuit_breaker_alert, send_budget_cap_alert, send_budget_warning_alert, _ai_provider,
  send_ai_billing_alert, send_storage_alert,
)
from .montage import (  # noqa: F401
  montage_batch_email_html, send_montage_batch_report,
)
from .retention import (  # noqa: F401
  render_expiry_notice_email_html, send_render_expiry_notice, render_eviction_email_html,
  send_render_eviction_notice,
)
