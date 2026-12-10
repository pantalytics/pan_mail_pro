/** @odoo-module */
/**
 * `pan_mail_pro.copy_text`: a client action that puts `params.text` on the
 * clipboard and says so (Copy Approval Link, the Mail Pro canvas, E1). The
 * rows widget runs a row's action after an RPC, so the copy is the
 * browser's, not a button's own; where the clipboard is refused the text is
 * shown in the notification to copy by hand.
 */
import { registry } from "@web/core/registry";
import { browser } from "@web/core/browser/browser";

async function copyText(env, action) {
    const { text, message } = action.params || {};
    let copied = false;
    try {
        await browser.navigator.clipboard.writeText(text);
        copied = true;
    } catch {
        copied = false;
    }
    env.services.notification.add(copied ? message : text, {
        type: copied ? "success" : "info",
        sticky: !copied,
    });
}

registry.category("actions").add("pan_mail_pro.copy_text", copyText);
