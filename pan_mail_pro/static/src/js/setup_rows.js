/** @odoo-module */
/**
 * Rows, the Apple Settings way (#508, docs/plans/setup-flow.md).
 *
 * One card of rows per group: a label left, a grey value right and a
 * chevron, and the whole row is the click. A broken row carries Odoo's red
 * count in place of its value, nothing under its label: why it broke is on
 * the level the row opens, as a short red row with the fix as an action row
 * under it. What each row says is decided in Python and arrives as JSON
 * (`{groups: [{rows, title, section}]}`); a click calls
 * `action_open_row(key)` on the record's model. Used by Settings > Mail Pro
 * (`res.config.settings.x_setup_rows`), the Email Provider level
 * (`pan.mail.provider.level_rows`), a mailbox and its levels
 * (`pan.mail.mailbox.rows*`), a run (`pan.mail.sync.run.rows`) and My
 * Preferences (`res.users.x_pan_mail_rows`). pantalytics-odoo-ui,
 * reference/15-drill-down.md.
 *
 * A row may carry:
 * - `value`, `count` (the red badge in place of the value), `tone` ("danger":
 *   a red label, the reason something stopped; "link": the value in the link
 *   colour, Set Up), `disabled` + `reason`, `chevron: false`;
 * - `action: true` (the label in the link colour, no chevron: Run Now) or
 *   `destructive: true` (red, centred: Archive, Disconnect), `confirm`;
 * - `control` + `field`: a setting in its row (Odoo's own field widget for
 *   `field`, which the view declares): "toggle", "select", "date" or
 *   "many2one", with `options`, `context`, `domain`, `placeholder`,
 *   `required` and `readonly` as the field node would have them. A change
 *   is saved at once, as Apple's switches are; `action_open_row` is not
 *   called for those rows.
 * A row that opens nothing is a plain `div`, not a button. A group with
 * `section: "advanced"` is folded under Advanced, open by itself with the
 * summed count on its title when a row in it waits. `line` is ignored: the
 * rows say what is wrong with the count alone. `footer` is the one sentence
 * a screen may carry when its owner asked for it (the Email Provider level
 * while an administrator's mailbox sends the notifications, #509): muted,
 * small, under its card, and only the first group's that has one.
 * `tone: "muted"` greys a row's label: a warning, not something broken.
 * `pick: true` makes a row one choice of a list (the Notification Mailbox
 * level): the whole row is the click, `check: true` draws Apple's check on
 * the chosen one where the chevron would be.
 * A fact with nothing to say (no value, no count, no chevron, no tone: an
 * empty Plan, a Last Check that never happened) is not drawn at all.
 * An action that answers `{type: "ir.actions.act_window_close", mailpro_back:
 * true}` goes back one level, the way a choice in a picker does.
 */

import { Component, markup, onWillDestroy } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useRecordObserver } from "@web/model/relational_model/utils";
import { Field } from "@web/views/fields/field";
import { FormViewDialog } from "@web/views/view_dialogs/form_view_dialog";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { defineProps, useProps, useState } from "@pan_mail_pro/compat/owl";

// The Odoo field widget a control row draws its field with.
const CONTROL_WIDGETS = { toggle: "boolean_toggle" };

export class MailProRows extends Component {
    static template = "pan_mail_pro.MailProRows";
    static components = { Field };
    static propsSchema = { ...standardFieldProps };

    setup() {
        this.props = useProps();
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.state = useState({ busy: false });
        this.fieldInfos = {};
        this.gone = false;
        onWillDestroy(() => {
            this.gone = true;
        });
        // A setting in a row is saved the moment it changes, the toggle
        // and the pop-up alike. Odoo's boolean_toggle saves by itself; a
        // many2one or a date does not, so the change is caught here.
        this.seen = null;
        useRecordObserver((record) => this.saveControls(record));
    }

    get groups() {
        const raw = this.props.record.data[this.props.name];
        const groups = raw ? JSON.parse(raw).groups || [] : [];
        return groups
            .map((group) => ({ ...group, rows: (group.rows || []).filter((row) => !this.empty(row)) }))
            .filter((group) => group.rows.length);
    }

    empty(row) {
        // A fact row that says nothing: a label beside no value.
        return row.chevron === false && !row.value && !row.count && !row.tone
            && !row.action && !row.destructive && !row.control && !row.pick && !row.disabled;
    }

    get footerGroup() {
        return this.groups.find((group) => group.footer) || null;
    }

    get controlFields() {
        const names = [];
        for (const group of this.groups) {
            for (const row of group.rows || []) {
                if (row.control && row.field && row.control !== "toggle") {
                    names.push(row.field);
                }
            }
        }
        return names;
    }

    async saveControls(record) {
        const values = {};
        for (const name of this.controlFields) {
            if (name in record.data) {
                values[name] = JSON.stringify(record.data[name] ?? false);
            }
        }
        const seen = this.seen;
        this.seen = values;
        if (!seen || !record.resId || record.resModel === "res.config.settings") {
            return;
        }
        const changed = Object.keys(values).some((name) => name in seen && seen[name] !== values[name]);
        if (changed && (await record.isDirty())) {
            await record.save();
        }
    }

    opens(row) {
        // An action row (Run Now, Catch Up) has no chevron and is still the
        // click: its label is in the link colour instead.
        return !row.control && !row.disabled
            && (row.chevron !== false || row.destructive || row.action || row.pick);
    }

    rowClass(row) {
        return {
            "list-group-item-action": this.opens(row),
            "text-muted": row.disabled || row.tone === "muted",
            o_mailpro_row_static: !this.opens(row),
            "o_mailpro_row_destructive text-danger": row.destructive,
            o_mailpro_row_action: row.action,
            "o_mailpro_row_danger text-danger": row.tone === "danger",
            o_mailpro_row_setting: row.control,
            o_mailpro_row_busy: this.state.busy === row.key,
        };
    }

    groupCount(group) {
        return (group.rows || []).reduce((sum, row) => sum + (row.disabled ? 0 : row.count || 0), 0);
    }

    fieldInfo(row) {
        const spec = JSON.stringify([row.field, row.control, row.options, row.context,
            row.domain, row.placeholder, row.required, row.readonly]);
        if (this.fieldInfos[row.field]?.spec !== spec) {
            const record = this.props.record;
            const node = document.createElement("field");
            node.setAttribute("name", row.field);
            if (CONTROL_WIDGETS[row.control]) {
                node.setAttribute("widget", CONTROL_WIDGETS[row.control]);
            }
            for (const attr of ["context", "domain", "placeholder"]) {
                if (row[attr]) {
                    node.setAttribute(attr, row[attr]);
                }
            }
            node.setAttribute("options", JSON.stringify(row.options || {}));
            node.setAttribute("required", row.required ? "True" : "False");
            node.setAttribute("readonly", row.readonly ? "True" : "False");
            const models = { [record.resModel]: { fields: record.fields } };
            const info = Field.parseFieldNode(node, models, record.resModel, "form");
            this.fieldInfos[row.field] = { spec, info };
        }
        return this.fieldInfos[row.field].info;
    }

    async open(row) {
        if (!this.opens(row) || this.state.busy) {
            return;
        }
        if (row.confirm) {
            this.dialog.add(ConfirmationDialog, {
                body: row.confirm,
                confirmLabel: row.label,
                // Archive and Disconnect: the confirm is as red as the row.
                confirmClass: row.destructive ? "btn-danger" : "btn-primary",
                confirm: () => this.run(row),
                cancel: () => {},
            });
            return;
        }
        await this.run(row);
    }

    async run(row) {
        // An action row (Run Now) can take a while: the row says it is busy
        // and takes no second click meanwhile.
        this.state.busy = row.key;
        try {
            await this.execute(row);
        } finally {
            this.state.busy = false;
        }
    }

    keepSettingsApp() {
        const controller = this.action.currentController;
        const current = controller && controller.action;
        if (current && current.res_model === "res.config.settings") {
            current.context = { ...(current.context || {}), module: "pan_mail_pro" };
        }
    }

    /** Read the rows again, unless the action replaced this screen: after
     *  Disconnect's `soft_reload` the record belongs to a destroyed form, and
     *  loading it raised Odoo's "Component is destroyed" dialog. */
    async reload(record) {
        if (!this.gone) {
            await record.load();
        }
    }

    async execute(row) {
        const record = this.props.record;
        // A settings page is not saved for a click; a level is, if it changed
        // or was never saved (an account form's Test Connection).
        // `isDirty()` is a method on 17 to 20, and it flushes the field
        // being typed in first.
        const settings = record.resModel === "res.config.settings";
        if (!settings && (!record.resId || (await record.isDirty()))
                && !(await record.save())) {
            return;
        }
        const ids = settings ? [] : [record.resId];
        const action = await this.orm.call(record.resModel, "action_open_row", [ids, row.key]);
        if (settings && action && action.type === "ir.actions.act_window") {
            // The crumb back is Settings, and Settings opens on the app its
            // action names (`module`, settings_form_controller.js): on the
            // card the row was on, not on General Settings.
            this.keepSettingsApp();
        }
        if (action && action.type === "ir.actions.act_window_close" && action.mailpro_back) {
            // A choice in a picker: back to the level it was made for.
            if (this.env.inDialog) {
                await this.action.doAction({ type: "ir.actions.act_window_close" });
            } else if ((this.env.config?.breadcrumbs || []).length > 1) {
                await this.action.restore();
            } else {
                // Nothing to go back to (the picker opened on its own, after
                // a reload): `restore()` would throw ControllerNotFoundError.
                // The level it was made for, in its place.
                const level = await this.orm.call("pan.mail.provider", "action_open_current", []);
                await this.action.doAction(level, { stackPosition: "replaceCurrentAction" });
            }
            return;
        }
        // A button's action is cleaned by the server (`clean_action`) and its
        // help made markup by the action service; an orm call's is neither,
        // and doAction wants the views spelled out and the help as markup.
        if (action && action.type === "ir.actions.act_window") {
            if (!action.views) {
                action.views = (action.view_mode || "list,form").split(",").map((mode) => [
                    false,
                    mode === "tree" ? "list" : mode,
                ]);
            }
            if (typeof action.help === "string") {
                action.help = markup(action.help);
            }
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
            }, { onClose: () => this.reload(record) });
        } else if (action && action.type === "ir.actions.act_window") {
            await this.action.doAction(action, { onClose: () => this.reload(record) });
        } else if (action) {
            // A notification, a URL: the rows behind it may have changed.
            await this.action.doAction(action);
            await this.reload(record);
        } else {
            await this.reload(record);
        }
    }
}

defineProps(MailProRows);

registry.category("fields").add("mailpro_rows", {
    component: MailProRows,
    displayName: _t("Rows"),
    supportedTypes: ["text"],
});

/**
 * The red count of a list line (Mailboxes, Runs): the rows' own badge, with
 * the words a screen reader says instead of a bare number.
 */
export class MailProCount extends Component {
    static template = "pan_mail_pro.MailProCount";
    static propsSchema = { ...standardFieldProps };

    setup() {
        this.props = useProps();
    }

    get count() {
        return this.props.record.data[this.props.name] || 0;
    }
}

defineProps(MailProCount);

registry.category("fields").add("mailpro_count", {
    component: MailProCount,
    displayName: _t("Count"),
    supportedTypes: ["integer"],
});

/**
 * The How to Fix cell of the Issues list (the Mail Pro canvas, C5): the fix
 * in the link colour, and a click on it opens the fix (`action_fix`), not
 * the issue's own line. Empty on a resolved issue.
 */
export class MailProFix extends Component {
    static template = "pan_mail_pro.MailProFix";
    static propsSchema = { ...standardFieldProps };

    setup() {
        this.props = useProps();
        this.orm = useService("orm");
        this.action = useService("action");
    }

    get label() {
        const record = this.props.record;
        if (record.data.state === "resolved") {
            return "";
        }
        return record.data[this.props.name] || "";
    }

    async onClick(ev) {
        ev.stopPropagation();
        const record = this.props.record;
        const action = await this.orm.call(record.resModel, "action_fix", [[record.resId]]);
        if (!action) {
            return;
        }
        if (action.type === "ir.actions.act_window" && !action.views) {
            action.views = (action.view_mode || "list,form").split(",").map((mode) => [
                false,
                mode === "tree" ? "list" : mode,
            ]);
        }
        if (typeof action.help === "string") {
            action.help = markup(action.help);
        }
        await this.action.doAction(action, { onClose: () => record.model.load() });
    }
}

defineProps(MailProFix);

registry.category("fields").add("mailpro_fix", {
    component: MailProFix,
    displayName: _t("Fix"),
    supportedTypes: ["char"],
});
