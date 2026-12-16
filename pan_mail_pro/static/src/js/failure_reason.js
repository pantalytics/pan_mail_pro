/** @odoo-module */
/**
 * The red envelope on a mail that did not go out says why (#189).
 *
 * Odoo's popover over a failed send shows a headline from the notification's
 * `failure_type` and nothing else: "(Connection failed)", or "(Exception)"
 * for `unknown`. The sentence that says what happened and what to do is on
 * the notification's `failure_reason`, which `mail.mail._fail()` writes and
 * `mail.notification` sends on a failed row (`_to_store_defaults` on 19,
 * `_store_notification_fields` on 20). This puts it after the headline, in
 * the same muted line.
 *
 * A getter on Odoo's own record model rather than a template of ours: the
 * popover stays Odoo's, and a notification without a reason (a series that
 * does not send it, a delivered mail) reads exactly as it did.
 */
import { Notification } from "@mail/core/common/notification_model";
import { patch } from "@web/core/utils/patch";

patch(Notification.prototype, {
    get failureMessage() {
        const headline = super.failureMessage;
        const reason = (this.failure_reason || "").trim();
        return reason ? `${headline}: ${reason}` : headline;
    },
});
