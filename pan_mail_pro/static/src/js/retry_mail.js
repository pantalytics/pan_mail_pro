/** @odoo-module */
/**
 * Retry, in the popover behind the red envelope (Odoo 19 and 20).
 *
 * Odoo 18 opened its own Resend there; 19 dropped that wizard and the popover
 * only says what failed. One button, drawn when the server says this reader
 * may send this mail again and that it certainly did not leave
 * (`mail.message.pan_mail_can_retry`), and the same question is asked again
 * on the click. Asked over RPC when the popover opens rather than kept in the
 * store: the answer depends on who reads and on what the queue did since.
 *
 * The popover stays open after the click and its icon turns to queued, which
 * is Odoo's own answer (`mail.mail._sync_notifications` sends it). On 18 a
 * failure never opens this popover, so nothing is asked there.
 *
 * Which class draws the popover is Odoo's to say: `snailmail`, installed by
 * itself on nearly every database, puts one of its own in `Message`'s
 * components, over a template that inherits the one we add the button to. So
 * the class is read off `Message` when the first message is drawn, and the
 * template asks with `?.`: a class nobody patched has no button, never an
 * error.
 */
import { onWillStart } from "@odoo/owl";
import { Message } from "@mail/core/common/message";
import { useState } from "@pan_mail_pro/compat/owl";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";

/** A new object per class: `patch` ties `super` to the one it was given. */
const retryPatch = () => ({
    setup() {
        super.setup(...arguments);
        this.mailProOrm = useService("orm");
        this.mailProRetry = useState({ shown: false });
        onWillStart(async () => {
            const message = this.props.message;
            if (!message.failureNotifications?.length) {
                return;
            }
            try {
                this.mailProRetry.shown = await this.mailProOrm.silent.call(
                    "mail.message", "pan_mail_can_retry", [[message.id]]);
            } catch (error) {
                // The reason is what the popover is for; it opens without the
                // button rather than not at all.
                console.warn("[Mail Pro] could not ask about Retry", error);
            }
        });
    },

    async onClickMailProRetry() {
        // Gone before the answer, so a second click has nothing to press.
        this.mailProRetry.shown = false;
        await this.mailProOrm.call(
            "mail.message", "pan_mail_retry", [[this.props.message.id]]);
    },
});

const patched = new WeakSet();

patch(Message.prototype, {
    setup() {
        const Popover = this.constructor.components?.Popover;
        if (Popover && !patched.has(Popover)) {
            patched.add(Popover);
            patch(Popover.prototype, retryPatch());
        }
        super.setup(...arguments);
    },
});
