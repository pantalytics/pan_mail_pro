/** @odoo-module */
/**
 * Rows, the Apple Settings way (#508, docs/plans/setup-flow.md).
 *
 * One card of rows per group: a label left, a grey value right and a
 * chevron, and the whole row is the click. A broken row carries Odoo's red
 * count in place of its value and one short red line under its label; the
 * next step of the first set-up says "Set Up" in the link colour. What each
 * row says is decided in Python and arrives as JSON
 * (`{groups: [{rows, footer}]}`); a click calls `action_open_row(key)` on
 * the record's model. Used by Settings > Mail Pro (`res.config.settings.
 * x_setup_rows`), the Email Provider level (`pan.mail.provider.
 * level_rows`), a mailbox and its Sync page (`pan.mail.mailbox.rows_*`), a
 * run (`pan.mail.sync.run.rows`) and My Preferences (`res.users.
 * x_pan_mail_rows`). A group may carry a `title`; a row `action: true` (a
 * link-coloured label that does something, no chevron) or `tone: "danger"`
 * (a red label: the reason a sync stopped). pantalytics-odoo-ui, reference/15-drill-down.md.
 */

import { Component } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { FormViewDialog } from "@web/views/view_dialogs/form_view_dialog";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { defineProps, useProps } from "@pan_mail_pro/compat/owl";

export class MailProRows extends Component {
    static template = "pan_mail_pro.MailProRows";
    static propsSchema = { ...standardFieldProps };

    setup() {
        this.props = useProps();
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
    }

    get groups() {
        const raw = this.props.record.data[this.props.name];
        return raw ? JSON.parse(raw).groups || [] : [];
    }

    opens(row) {
        // An action row (Run Now, Catch Up) has no chevron and is still the
        // click: its label is in the link colour instead.
        return !row.disabled && (row.chevron !== false || row.destructive || row.action);
    }

    async open(row) {
        if (!this.opens(row)) {
            return;
        }
        if (row.confirm) {
            this.dialog.add(ConfirmationDialog, {
                body: row.confirm,
                confirmLabel: row.label,
                confirm: () => this.run(row),
                cancel: () => {},
            });
            return;
        }
        await this.run(row);
    }

    async run(row) {
        const record = this.props.record;
        // A settings page is not saved for a click; a level is, if it changed.
        const ids = record.resModel === "res.config.settings" ? [] : [record.resId];
        if (ids.length && record.isDirty && !(await record.save())) {
            return;
        }
        const action = await this.orm.call(record.resModel, "action_open_row", [ids, row.key]);
        // A button's action is cleaned by the server (`clean_action`); an
        // orm call's is not, and doAction wants the views spelled out.
        if (action && action.type === "ir.actions.act_window" && !action.views) {
            action.views = (action.view_mode || "list,form").split(",").map((mode) => [
                false,
                mode === "tree" ? "list" : mode,
            ]);
        }
        if (action && this.env.inDialog && action.type === "ir.actions.act_window"
                && action.target === "new" && action.res_id) {
            // A level of a dialog (My Preferences): a second action in a
            // dialog replaces the first, and the rows behind it would be
            // gone when the level closes. Stacked over it instead.
            this.dialog.add(FormViewDialog, {
                resModel: action.res_model,
                resId: action.res_id,
                viewId: action.views[0][0],
                title: action.name,
                context: action.context || {},
            }, { onClose: () => record.load() });
        } else if (action) {
            await this.action.doAction(action, { onClose: () => record.load() });
        } else {
            await record.load();
        }
    }
}

defineProps(MailProRows);

registry.category("fields").add("mailpro_rows", {
    component: MailProRows,
    displayName: _t("Rows"),
    supportedTypes: ["text"],
});
