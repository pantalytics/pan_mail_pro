/** @odoo-module */
/**
 * The conversation view: folders, conversations, the conversation, and the record.
 *
 * Everything on this screen is read through `pan.mail.conversation`, which
 * stores nothing. Every action is Odoo's own method on the record underneath,
 * so what happens here is what would have happened in the chatter.
 *
 * The record pane mounts Odoo's own form view. That is the one load-bearing
 * assumption in the whole screen, so it sits behind an error boundary: if the
 * form cannot render, the pane falls back to a link and the rest of the inbox
 * keeps working. It shows the record and never its chatter: this screen writes
 * in one pane, and what the chatter carried is the strip of four tabs over the
 * conversation -- Mail, Mail + notes, Files, Activities.
 *
 * The panes themselves are draggable and the two outer ones fold away; that
 * lives in `use_panes.js`, because how wide a pane is has nothing to do with
 * what is in it. Replying takes the conversation pane rather than a dialog
 * over the screen; that lives in `use_composer.js`.
 */

import { Component, onWillStart, onMounted, onPatched, onError, markup, toRaw } from "@odoo/owl";
import { useState, useSubEnv, useRef, useProps } from "@pan_mail_pro/compat/owl";
import { registry } from "@web/core/registry";
import { browser } from "@web/core/browser/browser";
import { useBus, useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { user } from "@web/core/user";
// The search bar is Odoo's own, over `mail.message`: the same box, the same
// autocomplete, the same facets, the same filter menu. What it produces is a
// domain, and a domain is all `pan.mail.conversation` ever wanted -- every
// conversation on this screen is a group of `mail.message` rows. The filters
// live in a search view (`view_pan_mail_inbox_search`), so adding one is an
// inherited view rather than a patched component.
import { SearchModel } from "@web/search/search_model";
import { SearchBar } from "@web/search/search_bar/search_bar";
import { View } from "@web/views/view";
import { FormRenderer } from "@web/views/form/form_renderer";
import { patch } from "@web/core/utils/patch";
// For its order only: the renderer's `mailComponents`, which the record pane
// changes, are set by this patch, so it has to be in place first.
import "@mail/chatter/web/form_renderer";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { defineProps } from "@pan_mail_pro/compat/owl";
import { fetchThread, storeModel, storeRecords, threadModel } from "@pan_mail_pro/compat/store";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { useDropdownState } from "@web/core/dropdown/dropdown_hooks";
import { _t } from "@web/core/l10n/translation";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { usePanes } from "./use_panes";
import { useImprove } from "../improve";
import { LinkDialog } from "./link_dialog";
import { VerifyDialog } from "./verify_dialog";
import { MailProAttachmentList } from "@pan_mail_pro/compat/attachment_list";
import { useAttachmentUploader } from "@mail/core/common/attachment_uploader_hook";
import { FileUploader } from "@web/views/fields/file_handler";
import { useComposer, ComposerForm } from "./use_composer";
import { Swipe } from "./swipe";
import { useInboxTour } from "./inbox_tour";
// The Activities tab draws Odoo's own activity card. Borrowing the component
// rather than restyling ours is what keeps the icons, the three state colours
// and Mark Done / Edit / Cancel identical to the chatter, for free and
// forever: a change Odoo makes to it arrives here with the upgrade.
import { Activity } from "@mail/core/web/activity";
import { FollowerList } from "@mail/core/web/follower_list";
import { compareDatetime } from "@mail/utils/common/misc";

const PAGE = 30;

// The folders that are read from the provider when the mailbox is your own.
// Under your own mailbox, Inbox is the inbox your mail client shows, not the
// subset Odoo imported: two folders called Inbox that list different mail is
// a screen that reads as broken. Drafts stays ours, because a saved composer
// is not provider mail. Everybody else's mailbox reads what Odoo imported.
// Kept in step with `LIVE_FOLDERS` in `models/pan_mail_conversation.py`.
const LIVE_FOLDERS = ["inbox", "sent", "archive", "trash"];

// The two of those that exist nowhere else: Odoo imports neither, so they
// are drawn under your own mailbox only, after the folders every mailbox
// has. Without them a mail you archived is the one you go back to the mail
// client for, which is the trip the live read exists to remove.
const LIVE_ONLY_FOLDERS = [
    { id: "archive", name: _t("Archive") },
    { id: "trash", name: _t("Deleted") },
];

// What you can ask of that folder, and the reason it exists: does Odoo have
// this mail. Two filters in the search view, carrying these context keys:
// the rows are a provider's answer that no domain over `mail.message`
// reaches, so the live read takes the question from the context instead.
// Both picked is the same as neither.
const NOT_IN_ODOO_KEY = "pan_mail_not_in_odoo";
const IN_ODOO_KEY = "pan_mail_in_odoo";
// Read state and the flag, for the same reason: the live folder's rows are
// the provider's answer, so these reach it as arguments and not as a domain.
const UNREAD_KEY = "pan_mail_unread";
const READ_KEY = "pan_mail_read";
const FLAGGED_KEY = "pan_mail_flagged";

// The icon beside each folder. Font Awesome, which Odoo already ships, drawn
// the way Outlook and Gmail draw the same three folders: a tray, a paper
// plane, a sheet being written on.
const FOLDER_ICONS = {
    inbox: "fa-inbox",
    sent: "fa-paper-plane-o",
    drafts: "fa-pencil-square-o",
    archive: "fa-archive",
    trash: "fa-trash-o",
};

// What a pane with nothing selected holds. A function rather than a constant:
// four lists shared between two selections is one stale thread away from a
// reply landing under the wrong subject.
const EMPTY_CONVERSATION = () => ({
    messages: [], records: [], rejected: [], activities: [], suggestion: false,
    // Your own unsent answers on this record. Nobody else's: the rule on
    // `pan.mail.draft` decides that, and the screen never asks for more.
    drafts: [],
    // The attachments as the mail store holds them: the ids in order, the
    // records themselves in `store`. See `files` below.
    files: { ids: [], store: {} },
});

// Which mailboxes stand open in the mailbox list. In the browser, next to the pane
// widths: it is the same kind of preference, per person and per monitor, and
// a table for it would have to be read on every open.
const MAILBOX_LIST_KEY = "pan_mail_pro.mailbox_list";

// Which mailbox this person reads in. Next to the folds, for the same reason:
// somebody with six accounts who works one of them does not want to pick it
// again every morning, and somebody who reads them together does not want to
// leave All mailboxes every time. `0` is All mailboxes -- the same key the
// counts and the folds are stored under.
const MAILBOX_KEY = "pan_mail_pro.mailbox";

// Which of the four readings of a conversation this person left open. Theirs
// rather than the conversation's: somebody clearing an inbox stays in Mail,
// somebody catching up on a deal stays in Mail + notes.
const TAB_KEY = "pan_mail_pro.tab";
const TAB_IDS = ["mail", "all", "files", "activities"];

/** The tab this person last read in, or Mail. */
function restoreTab() {
    try {
        const stored = browser.localStorage.getItem(TAB_KEY);
        return TAB_IDS.includes(stored) ? stored : "mail";
    } catch {
        return "mail";
    }
}

/** The mailbox this person last read in, as a key: an id, 0, or undefined. */
function restoreMailbox() {
    try {
        const stored = Number(browser.localStorage.getItem(MAILBOX_KEY));
        return Number.isFinite(stored) && stored >= 0 ? stored : undefined;
    } catch {
        return undefined;
    }
}

// What the server said, for the banner. An RPC failure carries the reason the
// call refused -- a missing column after a deploy that never upgraded, a model
// that is not there, an access error -- and hiding it behind "something went
// wrong" turns a one-line answer into a log-reading session. One line, never
// the traceback: the details dialog is Odoo's job, not this banner's.
function serverReason(error) {
    const reason = error?.data?.message || error?.message || "";
    return String(reason).split("\n")[0].trim().slice(0, 300);
}

/** Stored state is somebody else's data by the time we read it back. */
function restoreExpanded() {
    try {
        const stored = JSON.parse(browser.localStorage.getItem(MAILBOX_LIST_KEY) || "null");
        return Array.isArray(stored) ? stored.filter(Number.isFinite) : [];
    } catch {
        return []; // Private window, cleared storage, a half-written value.
    }
}

// The quoted history, as the clients people write to us from mark it:
// Outlook (the divider it inserts and the header block it draws), Gmail and
// Apple Mail (`gmail_quote`, and the blockquote everyone falls back to),
// Thunderbird (`moz-cite-prefix`), and Odoo's own composer, which tags the
// history it quotes with `data-o-mail-quote`.
const QUOTE_MARKERS = [
    "blockquote",
    ".gmail_quote",
    ".moz-cite-prefix",
    "[data-o-mail-quote]",
    "#divRplyFwdMsg",
    "#appendonsend",
    ".OutlookMessageHeader",
].join(", ");

// The attributes the server moved to `data-pan-<name>` so a remote image is
// not fetched on open (`hold_remote_images`, #316). Show images moves them back.
const HELD_ATTRIBUTES = ["src", "srcset", "background", "poster", "style"];

/**
 * What the form in the record pane mounts where its chatter would be.
 *
 * Nothing on screen, and that has to mean no messages either. The pane used
 * to mount Odoo's chatter and hide it, and an image in a message that is
 * not displayed is still fetched: every remote image the conversation beside
 * it was holding back went out on open (#549). The one thing the form needs
 * from a chatter is the record's attachments, on a form that previews them
 * (an invoice and its PDF).
 */
class RecordPaneChatter extends Component {
    static template = "pan_mail_pro.RecordPaneChatter";
    static propsSchema = ["*"];

    setup() {
        this.props = useProps();
        const store = useService("mail.store");
        onMounted(() => {
            if (this.props.hasAttachmentPreview) {
                const { threadModel: model, threadId: id } = this.props;
                fetchThread(threadModel(store).insert({ model, id }), ["attachments"]);
            }
        });
    }
}
defineProps(RecordPaneChatter);

// The component and not `mailLayout()`: answering "NONE" there would take the
// attachment preview along, and misses a form with its chatter in the sheet.
patch(FormRenderer.prototype, {
    setup() {
        super.setup(...arguments);
        if (this.env.mailproRecordPane) {
            this.mailComponents = { ...this.mailComponents, Chatter: RecordPaneChatter };
        }
    },
});

/** The record pane, isolated so a form-view failure cannot take the page. */
export class OdooRecordPane extends Component {
    static template = "pan_mail_pro.OdooRecordPane";
    static components = { View };
    static propsSchema = {
        record: { type: Object, optional: true },
        zoomed: { type: Boolean, optional: true },
        zoomLabel: { type: String, optional: true },
        slots: { type: Object, optional: true },
        onToggleZoom: { type: Function, optional: true },
    };

    setup() {
        this.props = useProps();
        this.action = useService("action");
        this.state = useState({ failed: false });
        // The form view inherits the action's `config` and names the action
        // after the record it shows. That is right when the form *is* the
        // screen and wrong here, where it is one pane of the Inbox: the
        // breadcrumb and the tab would read as the record, or as nothing at
        // all. The pane gets a config whose rename is a no-op.
        useSubEnv({
            config: {
                ...this.env.config,
                setDisplayName: () => {},
            },
            // Read by the form's renderer, above: no chatter in this pane.
            mailproRecordPane: true,
        });
        onError((error) => {
            console.warn("[Mail Pro] record pane fell back", error);
            this.state.failed = true;
        });
    }

    get viewProps() {
        return {
            type: "form",
            resModel: this.props.record.model,
            resId: this.props.record.res_id,
            display: { controlPanel: false },
        };
    }

    openRecord() {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: this.props.record.model,
            res_id: this.props.record.res_id,
            views: [[false, "form"]],
        });
    }
}
defineProps(OdooRecordPane);

export class ConversationView extends Component {
    static template = "pan_mail_pro.ConversationView";
    static components = {
        OdooRecordPane, ComposerForm, Activity, MailProAttachmentList, FileUploader,
        Dropdown, FollowerList, SearchBar,
    };
    static propsSchema = ["*"];
    // A client action's name in the browser tab is the component's, not the
    // action record's, and without this the tab reads "Unnamed". The
    // breadcrumb it also fed is gone with the navbar this action replaced;
    // the tab is not, and it is what a second window is picked from.
    static displayName = _t("Inbox");

    setup() {
        this.props = useProps();
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        // Odoo's activity card reads its activity out of the mail store, not
        // out of a dict we hand it, and the Files tab is Odoo's own attachment
        // list over the same store: preview, download, delete, and an upload
        // that lands on the record rather than in a copy of it.
        this.mailStore = useService("mail.store");
        this.attachmentUploader = useAttachmentUploader();
        // The follower list is Odoo's own, in the dropdown the chatter's
        // people icon opens: Follow, Unfollow, Add Followers, the subtype
        // edit. The Inbox adds the button and nothing else.
        this.followerListDropdown = useDropdownState();
        this.panes = usePanes();
        // A phone moves between its panes the way a phone mail app does:
        // the list is left of the conversation and the Odoo record right of
        // it, so a finger on the conversation goes either way and a finger
        // on the record only back. Not while writing: a draft is not
        // something a stray thumb should be able to leave.
        this.conversationSwipe = new Swipe({
            enabled: () => this.panes.state.small && !this.composer.state.open
                && !this.panes.state.zoom && Boolean(this.state.selected),
            onRight: () => this.backToList(),
            onLeft: () => this.showOdooRecordScreen(),
            can: (dir) => dir === "right" || this.showOdooRecordButton,
        });
        this.odooRecordSwipe = new Swipe({
            enabled: () => this.panes.state.small && this.panes.state.zoom,
            onRight: (dx) => this.toggleZoom(dx),
        });
        this.composer = useComposer({
            onSent: () => this.onReplySent(),
            onFailed: () => this.onReplyFailed(),
            onDraftSaved: (row) => this.onDraftSaved(row),
        });
        // Help improve Mail Pro: a no-op unless the session says otherwise.
        // Every `capture` below names a screen or a button, never content.
        this.improve = useImprove();
        // The tour of how mail and records are linked (#393): Odoo's own
        // `web_tour`, offered once the list has mail and on the "?" after.
        this.tour = useInboxTour();
        // Odoo's own search model, over `mail.message`. `useSubEnv` is how
        // `SearchBar` finds it, the same way every view in the web client
        // hands it to its control panel. Everything the reader types, picks
        // or removes comes back out of it as one domain.
        this.searchModel = new SearchModel(this.env, {
            orm: this.orm,
            view: useService("view"),
            field: useService("field"),
            name: useService("name"),
            dialog: this.dialog,
            // 19 and 20 have the service; 18 has neither it nor a use for it.
            treeProcessor: "tree_processor" in this.env.services ? useService("tree_processor") : undefined,
        });
        useSubEnv({ searchModel: this.searchModel });
        useBus(this.searchModel, "update", () => this.onSearch());
        // The pane row, so Expand can measure where the record's own pane
        // starts before it slides over the other three.
        this.panesRef = useRef("panesRef");
        // The whole screen, top bar included: where a focus is looked for
        // once the DOM has been redrawn.
        this.rootRef = useRef("rootRef");

        // Door 1: the chatter's Open in mail names the record it came from,
        // and whether one conversation is the answer or the reader has to
        // pick. The client action takes no params of its own, so it arrives
        // in the context. See static/src/js/chatter_door.js.
        const context = this.props.action?.context || {};
        // Take the tour on Settings once Mail Pro is up and running (#391):
        // the tour starts once the list has mail, the way it is offered.
        // Taken off the context, so a way back to this Inbox is not a second
        // tour.
        this.takeTour = Boolean(context.pan_mail_tour);
        delete context.pan_mail_tour;
        this.openedOn = context.pan_mail_model && context.pan_mail_res_id
            ? {
                  model: context.pan_mail_model,
                  res_id: context.pan_mail_res_id,
                  select: context.pan_mail_select !== false,
              }
            : null;

        // Two request tokens, one per pane. Somebody who clicks three folders
        // in a second starts three reads, and without these the slowest answer
        // wins the screen -- which need not be the one they asked for last.
        this.listSeq = 0;
        this.conversationSeq = 0;
        // The read each pane is waiting on, so a newer click can abort it.
        // The token above already keeps a stale answer off the screen; the
        // abort also hands the browser its connection back, and a browser
        // holds six to a host -- ten clicks through a slow mailbox would
        // otherwise queue the eleventh behind them. An aborted read rejects,
        // and its catch sees the newer token and stays quiet: a read that
        // never settled instead left every caller awaiting it hanging, the
        // confirmation dialog of Delete draft among them.
        this.listRequest = null;
        this.conversationRequest = null;
        // The last list read that also recounted the mailbox list, so a count
        // asked for before it cannot land over the numbers it brought.
        this.countedSeq = 0;
        // Bumped whenever the unfolded threads are thrown away, so a thread
        // read that was already out cannot reopen one under another list.
        this.threadGen = 0;

        // Where the keyboard goes once the screen has redrawn. Several
        // controls here remove themselves when pressed -- Reply when the
        // composer opens, Send when it closes, the step back on a phone --
        // and a removed control drops focus on <body>, so the next Tab
        // starts from the top of the page. The element to land on exists
        // only after the patch, so the wish is noted here and honoured in
        // `onPatched`, which runs once the DOM is in place.
        this.pendingFocus = null;
        onPatched(() => this.applyPendingFocus());

        this.state = useState({
            loading: true,
            // The list on screen answers the previous folder, mailbox or
            // search while the next one is read. Drawn dimmed rather than
            // replaced, so a fast answer swaps rows and a slow one says so.
            stale: false,
            // The conversation pane is waiting for its read. Its own flag,
            // because the pane draws its skeleton instead of a body that
            // does not belong to the row picked -- "Linked to nothing
            // yet" over a conversation that is.
            conversationLoading: false,
            // Whether this Odoo is connected to a Pantalytics account. Until
            // it is, the screen is one button and nothing else: the read
            // layer refuses anyway, and four empty panes over a refusal is a
            // product that looks finished and is not.
            connected: true,
            // Whether the database has any mailbox. Without one the screen
            // is the way to step 4, not chatter mail (`inbox_has_mailbox`).
            hasMailbox: true,
            // Whether this person may link mail to a record: `link_to`'s own
            // rule, off the session (`pan_mail_can_link`). Every button that
            // links reads it, and so does the tour, which only teaches
            // linking to somebody who can (#401).
            canLink: Boolean(session.pan_mail_can_link),
            // What the gate says and what its button does (`inbox_gate`), and
            // whether it is doing it, so a second press does not start a
            // second.
            gate: { action: "connect", title: "", note: "" },
            connecting: false,
            error: "",
            // The banner says what broke, not only that something did, and
            // what to do about it when the server can name it.
            errorReason: "",
            errorRemedy: "",
            folder: "inbox",
            // Two dimensions, two controls: the mailbox list says where you
            // are, the search bar says what you are looking for in there.
            // Naming our own states as folders made the mailbox list read
            // like a filter panel next to the mail client everybody also has
            // open, so they are filters in the search view instead.
            mailboxes: [],
            mailboxId: null,
            // The mailbox list, the way Outlook draws it: every mailbox can stand
            // open or folded, and folding one does not close the mail you
            // are reading. `counts` is keyed by mailbox id (0 when there is
            // no mailbox yet), so a folded mailbox costs no query at all.
            expanded: {},
            counts: {},
            // The mailboxes this reader may open in full, which is their own
            // and nobody else's -- the server decides that, this is the
            // answer. Empty for somebody who reads only shared mailboxes,
            // and then the live folder is simply not drawn.
            liveIds: [],
            // What `live_mailboxes` said about each of them, by id: whether
            // this session has the provider's word that the reader is the
            // sign-in behind it (`verified`), and how to get that word.
            liveInfo: {},
            // The live message being read, when it is one Odoo does not
            // have. A conversation and a loose message are different things
            // on screen: this one has no thread, no record and no reply,
            // only what it says and a button to file it.
            live: null,
            liveBusy: false,
            liveConnected: true,
            conversations: [],
            // Door 1's narrowing: while it is set the list is the mail on one
            // record rather than the mail in one mailbox. Any folder,
            // mailbox or search leaves it, because each of those is a
            // question about a mailbox.
            record: null,
            limit: PAGE,
            hasMore: false,
            // The next page is on its way: Load more is pressed once.
            loadingMore: false,
            selected: null,
            // The chevron, the way Outlook draws a conversation list: a row
            // says how many mails are in there, and unfolding it says which.
            // Keyed by the row's own key, so folding one thread says nothing
            // about the next. `thread` is the cache the fold reads back.
            unfolded: {},
            thread: {},
            threadLoading: {},
            // What a new mail is being written on, while one is: the record
            // picked in the dialog, by model, id and name. The composer reads
            // its target from its own context; this is for the head.
            compose: null,
            tab: restoreTab(),
            conversation: EMPTY_CONVERSATION(),
            // The ids whose activity cards are in the mail store. A card
            // lives in the store rather than in this state, so this list is
            // both what the tab draws and what tells Owl the second read
            // arrived.
            activityIds: [],
            // Which messages are open, whose quoted history is unfolded, and
            // whose header shows the full From / To / Cc / Date block. Keyed
            // by message id, so a thread that reloads under a reply keeps
            // nothing from the conversation before it.
            open: {},
            quotes: {},
            details: {},
            showRejected: false,
        });

        // Splitting a body into "what was written" and "what was quoted" is a
        // parse per message, and Owl re-renders this pane on every hover
        // state. Outside `state` on purpose: it is derived from a message that
        // cannot change, so it is a cache and not a fact.
        this.split = new Map();
        // Each row's menu, kept per row: see `rowMenuItems`. Weak, so a list
        // that is read again takes its old rows' menus with it.
        this.rowMenus = new WeakMap();

        onWillStart(async () => {
            // The session's answer is a page load old. When it says no, ask
            // once more: an admin who connected in Settings a minute ago and
            // came here has not reloaded anything, and must not meet the
            // gate again. The same call collects a key that was approved and
            // not picked up yet, so coming back from the approval page by
            // any road opens the Inbox with nothing to press.
            if (session.pan_mail_connected) {
                this.state.connected = true;
            } else {
                const gate = await this.orm.call("pan.mail.license", "inbox_gate", []);
                this.state.connected = gate.connected;
                this.state.gate = gate;
            }
            if (!this.state.connected) {
                this.state.loading = false;
                return;
            }
            // Only what the frame needs to draw: the mailboxes and the search
            // bar. The bar's view is asked for beside the mailboxes rather
            // than after them, so the screen is two round trips from the
            // click and not three.
            await Promise.all([
                this.orm.call("pan.mail.conversation", "inbox_has_mailbox", [])
                    .then((has) => (this.state.hasMailbox = has)),
                this.loadMailboxes(),
                this.orm.call("pan.mail.conversation", "inbox_search_view_id", [])
                    .then((searchViewId) => this.searchModel.load({
                        resModel: "mail.message",
                        searchViewId,
                        // Filters, and nothing else. Group By is a question
                        // about a list over a table and this list is a
                        // mailbox: the grouping is the conversation. A
                        // favourite would be a saved search per model rather
                        // than per screen, which is a promise this one cannot
                        // keep.
                        searchMenuTypes: ["filter"],
                    })),
            ]);
            if (this.openedOn) {
                this.state.record = {
                    model: this.openedOn.model,
                    res_id: this.openedOn.res_id,
                    name: "",
                };
                // Mail on a record, wherever it arrived: the reader came from
                // the record and not from a mailbox, and the thread they want
                // may well have been synced by another one.
                this.state.mailboxId = null;
            }
        });

        // The list and the conversation are read once the four panes are on
        // screen, not before: Owl mounts nothing until `onWillStart` is done,
        // so everything awaited there is time spent looking at a blank page.
        // Drawn first, each pane holds its own skeleton until its answer
        // arrives (docs/plans/smooth-inbox.md, step 1).
        onMounted(() => {
            if (!this.state.connected || !this.state.hasMailbox) {
                return;
            }
            this.refresh({ select: this.openedOn ? this.openedOn.select : true });
            // Not awaited either: this only corrects the dots on the list.
            // Waiting would make the first paint as slow as the provider is.
            this.refreshReadState();
        });
    }

    // ----------------------------------------------------------------- load

    /** Only an administrator may connect, so only they get the button. */
    get isAdmin() {
        return user.isAdmin;
    }

    /** A copy (staging, a restore, or what the platform's answer calls
     *  staging): mail is shown in the host's catcher, never sent, and nothing
     *  is read. The session says so, the way `neutralization.py` detects it;
     *  there is no switch to read. The gate's Connect works on it as
     *  anywhere, and pairs it as staging (#384). */
    get isCopy() {
        return !!session.pan_mail_copy;
    }

    /** Connect from the gate itself (#380): the pairing starts here and the
     *  approval page opens in this tab. After Approve the platform sends the
     *  browser to `/mail_pro/pantalytics/return`, which collects the key and
     *  lands back on this screen, the place it was pressed on. Before, the
     *  button opened Settings, where a second Connect button and "Not
     *  connected" read as if the first click had failed.
     *
     *  Linked and not confirmed yet: the button asks Pantalytics again, here.
     *  A link the answer said no to (no plan) is not fixed by a new pairing:
     *  the account page says what is. */
    async connectPantalytics() {
        if (this.state.connecting) {
            return;
        }
        this.state.connecting = true;
        const { pathname, search, hash } = browser.location;
        try {
            if (this.state.gate.action === "check") {
                const gate = await this.orm.call("pan.mail.license", "action_check_again", []);
                if (gate.connected) {
                    // The session says not connected until the page loads.
                    browser.location.reload();
                } else {
                    this.state.gate = gate;
                }
                return;
            }
            if (this.state.gate.action === "account") {
                await this.action.doAction(
                    await this.orm.call("pan.mail.license", "action_open_account", []));
                return;
            }
            const action = await this.orm.call("pan.mail.license", "action_connect_open", [], {
                context: { pan_mail_back: pathname + search + hash },
            });
            await this.action.doAction(action);
        } finally {
            this.state.connecting = false;
        }
    }

    get gateButton() {
        return {
            connect: _t("Connect to Pantalytics"),
            check: _t("Check Again"),
            account: _t("Pantalytics Account"),
        }[this.state.gate.action];
    }

    /** Settings, Mail Pro: the same URL the OAuth controller and the mailbox
     *  list send people to, the hash selecting the tab. The setup checklist
     *  lives there, so the no-mailbox gate opens it too. */
    openConnectSettings() {
        this.action.doAction({
            type: "ir.actions.act_url",
            url: "/odoo/settings#pan_mail_pro",
            target: "self",
        });
    }

    async loadMailboxes() {
        // Your own mailbox and the shared ones: not a colleague's personal
        // one, for an administrator either (`_listed_mailbox_domain` says why).
        // `status_message` is empty on a healthy mailbox, which is the whole
        // interface: this pane shows a marker on a truthy value and nothing at
        // all otherwise, rather than deciding for itself what healthy looks
        // like. The mailbox form's alert reads the same string.
        // The live mailboxes beside the list of mailboxes rather than after
        // it: neither answer depends on the other.
        const [mailboxes, live] = await Promise.all([
            this.orm.call("pan.mail.conversation", "inbox_mailboxes", []),
            this.orm.call("pan.mail.conversation", "live_mailboxes", []).catch((error) => {
                // No live folder is a smaller inbox, not a broken one.
                console.warn("[Mail Pro] live mailboxes failed", error);
                return [];
            }),
        ]);
        this.state.mailboxes = mailboxes;
        this.state.liveIds = live.map((mailbox) => mailbox.id);
        this.state.liveInfo = Object.fromEntries(live.map((mailbox) => [mailbox.id, mailbox]));
        const known = new Set(this.state.mailboxes.map((mailbox) => mailbox.id));
        // Where this person left off, then where they land by default: All
        // mailboxes when there is more than one, that one when there is not.
        // A single-mailbox database has no All row to land in.
        const stored = restoreMailbox();
        if (stored && known.has(stored)) {
            this.state.mailboxId = stored;
        } else if (stored === 0 && this.showAllMailboxes) {
            this.state.mailboxId = null;
        } else if (this.state.mailboxes.length && !this.showAllMailboxes) {
            this.state.mailboxId = this.state.mailboxes[0].id;
        }
        // Where leaving door 1's narrowing puts the reader back.
        this.defaultMailboxId = this.state.mailboxId;
        // What stood open last time, minus the mailboxes that are gone. The
        // one you land in is always open: a mailbox list that opens fully folded
        // hides the folder you are looking at.
        for (const id of restoreExpanded()) {
            if (id === 0 ? this.showAllMailboxes : known.has(id)) {
                this.state.expanded[id] = true;
            }
        }
        this.state.expanded[this.mailboxKey()] = true;
    }

    /**
     * The key a mailbox's folders are stored under; 0 is "every mailbox".
     *
     * It means two things and they are the same query: with no mailbox
     * configured it is the reader's own mail, and with mailboxes it is all of
     * them. `_base_domain(mailbox_id=None)` is that query on the server, so
     * All mailboxes is a row and a label over a read path that already exists.
     */
    mailboxKey(mailboxId) {
        return (mailboxId === undefined ? this.state.mailboxId : mailboxId) || 0;
    }

    /**
     * Is there an All mailboxes row at all.
     *
     * Only with more than one mailbox. With one, the row is a second copy of
     * the only mailbox under it, one line up.
     */
    get showAllMailboxes() {
        return this.state.mailboxes.length > 1;
    }

    /**
     * Does the open thread hold mail from more than one mailbox.
     *
     * The pane reads the whole record, so a thread two colleagues are on
     * arrives half in each mailbox. Then every message says which one it
     * came in on; with one mailbox it is the same answer on every line.
     */
    get threadSpansMailboxes() {
        const mailboxes = new Set(
            (this.state.conversation.messages || [])
                .map((m) => m.mailbox)
                .filter(Boolean)
        );
        return mailboxes.size > 1;
    }

    /** Does the list on screen hold mail from more than one mailbox. */
    get spansMailboxes() {
        return this.showAllMailboxes && !this.state.mailboxId;
    }

    /**
     * Is the list All mailboxes, rather than door 1's "wherever it arrived".
     *
     * Both have no mailbox, and they want opposite things from that. The
     * folder wants what its label says: the mail that is in a mailbox, all of
     * them. Door 1 wants one record's correspondence including the mail no
     * mailbox owns, which is what the chatter sent before this module existed.
     */
    get allMailboxes() {
        return this.spansMailboxes && !this.state.record;
    }

    /** The mailbox on a row, short: `sales` rather than sales@example.com. */
    mailboxLocal(address) {
        return (address || "").split("@")[0];
    }

    /** The mailboxes whose folders are on screen, so whose counts we need. */
    expandedKeys() {
        const keys = this.state.mailboxes
            .map((mailbox) => mailbox.id)
            .filter((id) => this.state.expanded[id]);
        if (this.showAllMailboxes && this.state.expanded[0]) {
            keys.unshift(0);
        }
        // Without a mailbox the mailbox list still shows the reader's own folders,
        // and the open mailbox is counted even when its folders are folded:
        // the empty state names the folder you are in.
        const active = this.mailboxKey();
        return keys.includes(active) ? keys : [...keys, active];
    }

    /** Remember where this person reads, next to the folds and the widths. */
    saveMailbox() {
        try {
            browser.localStorage.setItem(MAILBOX_KEY, String(this.mailboxKey()));
        } catch {
            // A mailbox nobody can store is still the one you are reading.
        }
    }

    saveExpanded() {
        try {
            browser.localStorage.setItem(
                MAILBOX_LIST_KEY,
                JSON.stringify(Object.keys(this.state.expanded)
                    .filter((id) => this.state.expanded[id])
                    .map(Number)));
        } catch {
            // A mailbox list nobody can store is still a mailbox list you can fold today.
        }
    }

    /**
     * Ask the provider which mail is unread, then redraw if it disagreed.
     *
     * Beside the list load rather than before it: the screen paints from what
     * Odoo already knows, and the correction arrives a moment later if there
     * is one. Waiting for a network call before the first row appears would
     * make every visit to the Inbox as slow as the provider is.
     *
     * Throttled server-side per mailbox, so clicking between folders costs one
     * call a minute, and silent on failure: an unreachable provider leaves the
     * mirror as it was.
     */
    async refreshReadState() {
        try {
            const changed = await this.orm.silent.call(
                "pan.mail.conversation", "refresh_read_state", [], {
                    mailbox_id: this.state.mailboxId,
                });
            if (changed) {
                // The numbers in the mailbox list only move with the read
                // state under a filter on it, so they are recounted only then.
                await this.refresh({
                    keepSelection: true, counts: this.countsFollowReadState,
                });
            }
        } catch (error) {
            console.warn("[Mail Pro] could not refresh read state", error);
        }
    }

    /**
     * Whether the numbers in the mailbox list move when a mail is marked read.
     *
     * The folders count mail, and reading a mail moves it to no other folder.
     * The one exception is the search bar asking for unread mail: then the
     * row just opened leaves the count. `x_is_read` is the mirror that
     * filter reads (`view_pan_mail_inbox_search`), so its presence in the
     * domain is the whole test.
     */
    get countsFollowReadState() {
        return JSON.stringify(this.searchModel.domain || []).includes("x_is_read");
    }

    /**
     * What every read of the list takes: the mailbox, the search, and door
     * 1's record when the list is one record's mail.
     */
    listArgs() {
        const record = this.state.record
            ? { record_model: this.state.record.model,
                record_id: this.state.record.res_id }
            : {};
        return {
            mailbox_id: this.state.mailboxId,
            ...this.searchArgs(),
            in_a_mailbox: this.allMailboxes,
            ...record,
            folder: this.state.folder,
        };
    }

    /**
     * Re-read the list, and the numbers beside the folders when asked.
     *
     * `counts` is on by default and off where the mailbox list cannot have
     * changed: another folder of the same mailbox, the next page, a narrower
     * live folder. The counts take the mailbox and the search and not the
     * folder, so a folder switch that recounts asks the same question again
     * once per unfolded mailbox and gets the same answer.
     */
    async refresh({ keepSelection = false, select = true, counts = true } = {}) {
        const seq = ++this.listSeq;
        this.state.loading = true;
        // A read under the same list (a reply going out, the read state
        // corrected) keeps it bright: nothing the reader asked for changed.
        this.state.stale = !keepSelection && !!this.state.conversations.length;
        this.state.error = "";
        this.state.errorReason = "";
        this.state.errorRemedy = "";
        if (!keepSelection) {
            // Another folder, filter or search is another list, and an
            // unfolded thread from the previous one would reopen under
            // whichever row happens to land on that key.
            this.state.unfolded = {};
            this.state.thread = {};
            this.state.threadLoading = {};
            this.threadGen++;
        }
        this.listRequest?.abort?.();
        try {
            const args = this.listArgs();
            // One count query per mailbox that is standing open. A folded
            // mailbox is not counted, which is what keeps a mailbox list of six
            // accounts from costing six times the queries of one.
            const keys = counts ? this.expandedKeys() : [];
            let [countRows, conversations] = await Promise.all([
                Promise.all(keys.map((key) => this.orm.call(
                    "pan.mail.conversation", "folder_counts", [], {
                        ...this.searchArgs(),
                        mailbox_id: key || null,
                        // The All mailboxes row counts what clicking it
                        // shows, whichever mailbox the list is in.
                        in_a_mailbox: !key && this.showAllMailboxes,
                    }))),
                // The live folder is read from the provider, so it takes
                // neither the domain the search bar built nor the folder the
                // counts are for.
                (this.listRequest = this.isLive
                    ? this.readLiveFolder()
                    // Before the proof, Archive and Deleted have nothing to
                    // list: Odoo imports neither. Inbox and Sent fall through
                    // to what it did import, the way every other mailbox reads.
                    : this.verifyNeeded && LIVE_ONLY_FOLDERS.some((f) => f.id === this.state.folder)
                    ? Promise.resolve([])
                    : this.orm.call("pan.mail.conversation", "search_conversations", [], {
                        ...args,
                        limit: this.state.limit,
                    })),
            ]);
            if (seq !== this.listSeq) {
                return; // A newer request is already on its way.
            }
            if (this.isLive) {
                this.state.liveConnected = conversations.connected;
                conversations = conversations.rows;
            }
            if (counts) {
                this.countedSeq = seq;
                this.state.counts = Object.fromEntries(
                    keys.map((key, index) => [key, countRows[index]]));
            }
            this.state.conversations = conversations;
            // The tour, the first time this person has mail in Odoo on
            // screen: a live row is not on a record, and the tour is about
            // the record. Not awaited: the list does not wait for it.
            if (conversations.some((row) => !row.live && !row.draft_id)) {
                if (this.takeTour) {
                    this.takeTour = false;
                    this.tour.take();
                } else {
                    this.tour.offer();
                }
            }
            // The live folder is the newest page and has no next one: the
            // provider contract's search takes a limit and no offset, so
            // older mail is a search term rather than a scroll.
            this.state.hasMore = !this.isLive
                && conversations.length >= this.state.limit;
            if (this.state.record && conversations.length) {
                // The record's own name, for the header over the narrowed
                // list. It comes off the mail rather than a read of its own.
                this.state.record.name = conversations[0].record_name || "";
            }
            // The list is the answer; the conversation below is the pane's
            // own read, with its own skeleton. Waiting for it here kept the
            // list dimmed for a second round trip it had nothing to do with.
            this.state.loading = false;
            this.state.stale = false;

            const stillThere = keepSelection && this.state.selected
                && conversations.some((row) => this.sameConversation(row, this.state.selected));
            if (!stillThere) {
                if (select && conversations.length && !this.panes.state.small) {
                    // A phone lands on the list, the way every mail client
                    // does: opening the first mail unasked is a screen the
                    // reader has to back out of before they have read it.
                    await this.select(conversations[0]);
                } else {
                    // A read still out for the row that left must not land
                    // on the empty pane.
                    this.conversationSeq++;
                    this.conversationRequest?.abort?.();
                    this.state.conversationLoading = false;
                    this.state.selected = null;
                    // A live mail open in the pane goes with its row: its
                    // header reads `state.selected`, and a filter that left
                    // nothing to select drew it over a null.
                    this.state.live = null;
                    this.state.conversation = EMPTY_CONVERSATION();
                }
            }
        } catch (error) {
            if (seq !== this.listSeq) {
                return; // Aborted or overtaken by a newer read: not a failure.
            }
            // Keep what the reader was looking at; say one line and offer a
            // retry rather than clearing the pane.
            this.improve.failed("conversation_list", error);
            if (seq === this.listSeq) {
                this.state.error = _t("Could not load your conversations.");
                this.state.errorReason = serverReason(error);
                this.loadRemedy(error);
            }
            console.warn("[Mail Pro] conversation list failed", error);
        } finally {
            if (seq === this.listSeq) {
                this.listRequest = null;
                this.state.loading = false;
                this.state.stale = false;
            }
        }
    }

    // ------------------------------------------------------------ live

    /**
     * Is the open folder the mailbox itself rather than what Odoo imported?
     * Door 1's record list is never live: it is one record's mail, which is
     * Odoo's question and not the provider's.
     */
    get isLive() {
        return this.liveFor(this.state.mailboxId, this.state.folder)
            && this.liveVerified(this.state.mailboxId);
    }

    /**
     * The folder would be live, and this session has not yet shown the
     * provider that the reader is the owner. Inbox and Sent then list what
     * Odoo imported, Archive and Deleted nothing, and the list carries the
     * one line that asks for the proof. The server refuses the live read
     * either way; this only decides what to draw instead.
     */
    get verifyNeeded() {
        return this.liveFor(this.state.mailboxId, this.state.folder)
            && !this.liveVerified(this.state.mailboxId);
    }

    liveFor(mailboxId, folder) {
        return !this.state.record
            && LIVE_FOLDERS.includes(folder)
            && this.isLiveMailbox(mailboxId);
    }

    /** May this mailbox be opened in full? Only its owner's own may. */
    isLiveMailbox(mailboxId) {
        return this.state.liveIds.includes(this.mailboxKey(mailboxId));
    }

    /** Has the provider confirmed, in this session, that it is the owner? */
    liveVerified(mailboxId) {
        return !!this.state.liveInfo[this.mailboxKey(mailboxId)]?.verified;
    }

    /** What the proof is asked with: the provider's name, or a password. */
    get verifyInfo() {
        return this.state.liveInfo[this.mailboxKey(this.state.mailboxId)] || {};
    }

    /**
     * Ask the provider to confirm it is the owner, for this session.
     *
     * A sign-in provider is a full page round trip: off to Microsoft or
     * Google with the address filled in, and back to this very folder. A
     * password provider has no screen to go to, so it is one field in a
     * dialog and the proof lands without leaving the page.
     */
    verifyMailbox() {
        const info = this.verifyInfo;
        if (!info.id) {
            return;
        }
        if (info.uses_oauth) {
            const back = encodeURIComponent(
                browser.location.pathname + browser.location.search + browser.location.hash);
            browser.location.assign(
                `/mail_pro/connect?verify=1&mailbox_id=${info.id}&back=${back}`);
            return;
        }
        this.dialog.add(VerifyDialog, {
            email: info.email,
            verify: (password) => this.orm.call(
                "pan.mail.conversation", "verify_mailbox_password", [],
                { mailbox_id: info.id, password }),
            onVerified: async () => {
                await this.loadMailboxes();
                await this.refresh();
            },
        });
    }

    /**
     * One page of the mailbox itself, as list rows.
     *
     * The rows come back in the same shape the imported list draws, so there
     * is one list component and one template: what a live row adds is
     * `linked`, and what it lacks is a `message_id`, because Odoo has no
     * message for it yet.
     */
    readLiveFolder() {
        const context = this.searchModel.context;
        const linked = context[IN_ODOO_KEY] === context[NOT_IN_ODOO_KEY] ? null
            : !!context[IN_ODOO_KEY];
        const unread = !!context[UNREAD_KEY] === !!context[READ_KEY] ? null
            : !!context[UNREAD_KEY];
        // The whole answer, `connected` included: `refresh` reads it once its
        // token says this answer is still the one on screen. Written here, a
        // slow live read landed "not connected" over the folder after it.
        return this.orm.call(
            "pan.mail.conversation", "live_messages", [], {
                mailbox_id: this.state.mailboxId,
                folder: this.state.folder,
                linked,
                unread,
                flagged: !!context[FLAGGED_KEY],
                // The words out of the search bar, handed to the provider
                // rather than compiled into a domain: this folder searches
                // the whole mailbox, which is the one thing it does better
                // than the imported list beside it.
                search: this.searchText(),
            });
    }

    /**
     * Read a live message that Odoo does not have.
     *
     * Not a conversation: there is no thread to draw, no record beside it and
     * nothing to reply to yet. What the pane shows is the mail and the one
     * button that changes that.
     */
    async readLiveMessage(row) {
        const seq = ++this.conversationSeq;
        this.conversationRequest?.abort?.();
        try {
            const message = await (this.conversationRequest = this.orm.call(
                "pan.mail.conversation", "read_live_message", [], {
                    mailbox_id: this.state.mailboxId,
                    provider_message_id: row.live_id,
                }));
            if (seq === this.conversationSeq) {
                this.state.live = message;
            }
        } catch (error) {
            if (seq !== this.conversationSeq) {
                return; // Aborted or overtaken by a newer read: not a failure.
            }
            this.improve.failed("live_message", error);
            if (seq === this.conversationSeq) {
                this.state.error = _t("Could not open that email.");
            }
            console.warn("[Mail Pro] live message failed to open", error);
        } finally {
            if (seq === this.conversationSeq) {
                this.conversationRequest = null;
                this.state.conversationLoading = false;
            }
        }
    }

    /**
     * File the open live message in Odoo, on the record the reader picks.
     *
     * The moment a private read becomes Odoo data, which is why it is a
     * button and not something opening a message does on its own. Where it
     * lands is a question, asked in the same two steps as linking and New
     * Email (a kind of record, then the record), because a mail dropped on
     * the sender's contact is the "Linked to a contact" state: delivered, and
     * to a place nobody is looking.
     * The answer goes to the matcher as its first rule, so the next reply in
     * this conversation lands on the same record without being asked.
     */
    importLive() {
        const row = this.state.selected;
        if (!row || !row.live || this.state.liveBusy) {
            return;
        }
        this.dialog.add(LinkDialog, {
            title: _t("Add to Odoo on"),
            partnerId: this.state.live?.partner_id || false,
            correspondent: row.correspondent || "",
            onSelect: (model, resId) => this.importLiveOn(row, model, resId),
        });
    }

    async importLiveOn(row, model, resId) {
        this.state.liveBusy = true;
        try {
            const result = await this.orm.call(
                "pan.mail.conversation", "import_live_message", [], {
                    mailbox_id: this.state.mailboxId,
                    provider_message_id: row.live_id,
                    model,
                    res_id: resId,
                });
            if (!result.linked) {
                this.state.error = _t("Odoo would not take that email in.");
                return;
            }
            this.state.live = null;
            // The list without opening its first row: the row to open is the
            // one just filed, and opening both read the conversation twice.
            await this.refresh({ select: false });
            await this.select({
                ...row,
                linked: true,
                model: result.linked.model,
                res_id: result.linked.res_id,
                record_name: result.linked.name,
            });
        } catch (error) {
            this.improve.failed("live_import", error);
            this.state.error = _t("Could not add that email to Odoo.");
            console.warn("[Mail Pro] live import failed", error);
        } finally {
            this.state.liveBusy = false;
        }
    }

    /**
     * What to do about the failure, under the line that reports it.
     *
     * Two cases can be named honestly and no more. A request that never got
     * an answer is Odoo or the connection to it, and asking the server about
     * it would fail the same way. Everything else is the server's to explain,
     * so we ask it: the common answer is a database the deploy never
     * upgraded, which no error message in the browser can diagnose.
     */
    async loadRemedy(error) {
        if (!error?.data) {
            this.state.errorRemedy = _t(
                "Odoo did not answer. Check your connection and try again.");
            return;
        }
        try {
            this.state.errorRemedy = await this.orm.silent.call(
                "pan.mail.conversation", "failure_remedy", []);
        } catch {
            // The reason is already on screen; a second failure adds nothing.
            this.state.errorRemedy = "";
        }
    }

    sameConversation(left, right) {
        // A draft has no message to key on and there can be two of them on one
        // record, so its own id is what tells the rows apart. Undefined on
        // both sides for every other row, which is the ordinary case.
        // A live row has no message either, and every unlinked one has the
        // same empty model and res_id, so without its provider handle every
        // "Not in Odoo" row is the same conversation: pick one and the whole
        // folder paints selected. Undefined on every imported row.
        return left.model === right.model
            && left.res_id === right.res_id
            && left.message_id === right.message_id
            && (left.draft_id || false) === (right.draft_id || false)
            && (left.live_id || false) === (right.live_id || false);
    }

    /**
     * A conversation picked from the list: on a phone, that is also a step.
     *
     * The click also unfolds it, the way Outlook does: the conversation you
     * are reading is the one whose mails the list shows. One at a time --
     * a list that keeps every thread you have looked at open is a list you
     * scroll through your own history in -- so picking folds the rest back.
     */
    async pick(conversation) {
        this.panes.showConversation();
        this.focusNewPane(".o_mailpro_conversation_title");
        this.foldOthers(conversation);
        if (conversation.draft_id) {
            // A row in Drafts is an unsent mail, and there is one thing to do
            // with one: carry on writing it. So the conversation opens with
            // the composer already on it, in a single click.
            await this.continueDraft(conversation);
            return;
        }
        // Read before `select`, whose own mark on the imported copy clears it.
        const liveUnread = conversation.live && conversation.unread;
        const opened = this.select(conversation);
        if (conversation.count > 1 && !this.isUnfolded(conversation)) {
            await this.unfold(conversation);
        }
        await opened;
        // A mail from your own mailbox is marked read at the provider once it
        // is on screen, the way Outlook marks what you open: the dot here and
        // the one in Outlook are the same fact. Only on a pick, never on the
        // conversation the list opens by itself, and not when the read failed.
        if (liveUnread && (conversation.linked || this.state.live)
            && this.state.selected
            && this.sameConversation(this.state.selected, conversation)) {
            await this.liveMark(conversation, "read", { silent: true });
        }
    }

    /**
     * The row menu: the ⋮ on the row, and right-click on it, the way Outlook
     * does it. Right-click alone is invisible and has no touch equivalent, so
     * it only opens the button's menu. Odoo's spreadsheet version history uses
     * the same pairing.
     */
    rowMenuItems(conversation) {
        // The same array for the same row until what it says changes. A new
        // one on every render is a changed prop on every row's Dropdown, so
        // a hover anywhere on the screen redrew thirty menus nobody opened.
        const key = toRaw(conversation);
        const signature = `${conversation.unread}|${conversation.flagged}|${this.state.folder}`;
        const cached = this.rowMenus.get(key);
        if (cached && cached.signature === signature) {
            return cached.items;
        }
        const items = this.buildRowMenuItems(conversation);
        this.rowMenus.set(key, { signature, items });
        return items;
    }

    buildRowMenuItems(conversation) {
        if (conversation.live) {
            return this.liveRowMenuItems(conversation);
        }
        const items = [
            { id: "open", label: _t("Open conversation"), onSelected: () => this.pick(conversation) },
            {
                id: "read",
                label: conversation.unread ? _t("Mark read") : _t("Mark unread"),
                onSelected: () => this.setRead(conversation, conversation.unread),
            },
        ];
        if (this.state.canLink) {
            items.push({
                id: "link",
                label: _t("Link to…"),
                onSelected: async () => {
                    await this.pick(conversation);
                    this.openLinkDialog();
                },
            });
        }
        return items;
    }

    openRowMenu(ev, conversation) {
        // Drafts have no menu, and keep the browser's own.
        const button = ev.currentTarget.querySelector(".o_mailpro_row_menu");
        if (!button || conversation.draft_id) {
            return;
        }
        ev.preventDefault();
        button.click();
    }

    /** The key a conversation's unfolded thread is cached under. */
    conversationKey(conversation) {
        // A live row has no Odoo message to key on. It is also never
        // unfoldable -- one provider message is one row, count 1, no chevron
        // -- so this only has to be a key nothing else answers to.
        return conversation.message_id || conversation.live_id;
    }

    /** Is this conversation unfolded into the mails it is made of? */
    isUnfolded(conversation) {
        return !!this.state.unfolded[this.conversationKey(conversation)];
    }

    /** Those mails, or nothing at all while the read is still out. */
    threadOf(conversation) {
        return this.state.thread[this.conversationKey(conversation)] || [];
    }

    isThreadLoading(conversation) {
        return !!this.state.threadLoading[this.conversationKey(conversation)];
    }

    /**
     * The chevron: unfold a conversation into its own mails, one line each.
     *
     * The fold, and the one way to look into a conversation without opening
     * it: a chevron that also switched the pane would cost the reader the
     * conversation they had open to answer "how many of these are from her".
     * Opening a conversation unfolds it too, from `pick`.
     *
     * One read per conversation, kept until the list is rebuilt. Folding
     * keeps the rows, because folding and unfolding the same thread twice is
     * not two questions.
     */
    async toggleUnfold(conversation) {
        const key = this.conversationKey(conversation);
        if (this.state.unfolded[key]) {
            this.state.unfolded[key] = false;
            return;
        }
        await this.unfold(conversation);
    }

    /**
     * Unfold one conversation, reading its mails the first time it is asked.
     *
     * Both ways in end here: the chevron, and the click that opens the
     * conversation. So the rows are read once whichever one the reader used,
     * and a failure folds the row back either way.
     */
    async unfold(conversation) {
        const key = this.conversationKey(conversation);
        this.state.unfolded[key] = true;
        if (this.state.thread[key]) {
            return;
        }
        this.state.threadLoading[key] = true;
        const gen = this.threadGen;
        try {
            const rows = await this.orm.call(
                "pan.mail.conversation", "conversation_messages", [], {
                    model: conversation.model,
                    res_id: conversation.res_id,
                    message_id: conversation.message_id,
                    mailbox_id: this.threadMailboxId(conversation),
                });
            if (gen !== this.threadGen) {
                return; // The list was rebuilt; this thread is not on it.
            }
            this.state.thread[key] = rows;
        } catch (error) {
            if (gen !== this.threadGen) {
                return;
            }
            // Fold it back rather than leave an empty box standing open: the
            // row above it still opens the conversation, which is the way in
            // that matters.
            this.improve.failed("unfold", error);
            this.state.unfolded[key] = false;
            this.notification.add(
                _t("Could not read that conversation."), { type: "warning" });
            console.warn("[Mail Pro] could not unfold a conversation", error);
        } finally {
            if (gen === this.threadGen) {
                this.state.threadLoading[key] = false;
            }
        }
    }

    /** Everything else folds back: only what is being read stands open. */
    foldOthers(conversation) {
        const key = String(this.conversationKey(conversation));
        for (const other of Object.keys(this.state.unfolded)) {
            if (other !== key) {
                this.state.unfolded[other] = false;
            }
        }
    }

    /** A mail picked from under the chevron: the pane opens on that one. */
    async pickMessage(conversation, message) {
        this.panes.showConversation();
        this.focusNewPane(".o_mailpro_conversation_title");
        await this.select(conversation, { openMessageId: message.id });
    }

    /** The step back, on a phone. Nothing is deselected: the list marks it. */
    async backToList() {
        this.focusNewPane(".o_mailpro_conversation_list_title");
        await this.leaveComposer();
        this.state.compose = null;
        this.panes.showConversationList();
    }

    /**
     * On a phone a pane replaces the one the reader pressed in, so the
     * control they pressed is gone with it. The new pane's heading is where
     * the keyboard lands then. Elsewhere both panes stay up and the control
     * keeps the focus it had.
     */
    focusNewPane(selector) {
        if (this.panes.state.small) {
            this.focusAfterRender(selector);
        }
    }

    /**
     * Put the keyboard on the first of `selectors` that will take it, once
     * the screen has redrawn. One selector or a list: the heading a Send
     * leaves for may itself be behind a fold or in an inert pane, and the
     * next name on the list is where the keyboard goes then.
     */
    focusAfterRender(selectors) {
        this.pendingFocus = Array.isArray(selectors) ? selectors : [selectors];
    }

    /**
     * The `onPatched` half of `focusAfterRender`: the DOM is in place now.
     *
     * Nothing is assumed to be there. An element asked for may be behind a
     * fold, inside an inert pane, or not rendered at all, and the browser
     * refuses such a focus without a word -- so each one is tried and the
     * answer is read back from `document.activeElement`. Searched from the
     * screen's root rather than the pane row, so the top bar is somewhere
     * the keyboard can be sent.
     */
    applyPendingFocus() {
        const selectors = this.pendingFocus;
        if (!selectors) {
            return;
        }
        this.pendingFocus = null;
        const root = this.rootRef.el || this.panesRef.el?.closest(".o_mailpro_inbox");
        if (!root) {
            return;
        }
        for (const selector of selectors) {
            const target = root.querySelector(selector);
            if (!target || typeof target.focus !== "function") {
                continue;
            }
            target.focus();
            if (document.activeElement === target) {
                return;
            }
        }
    }

    /**
     * A pane folded or unfolded from the top bar. On a phone that is the
     * drawer, and a drawer is a dialog: the keyboard goes in with it, onto
     * the folder that is open, the mailbox that is open or the first
     * button there is, and comes back to the button that opened it. On a
     * monitor nothing moves: the button stays, and so does the keyboard.
     */
    togglePane(pane) {
        const opening = this.panes.folded(pane);
        this.panes.togglePane(pane);
        if (pane !== "mailbox_list" || !this.panes.state.small) {
            return;
        }
        if (opening) {
            this.focusAfterRender([
                ".o_mailpro_mailbox_list .o_mailpro_folder_active",
                ".o_mailpro_mailbox_list .o_mailpro_mailbox_active",
                ".o_mailpro_mailbox_list button",
            ]);
        } else {
            this.focusAfterRender([".o_mailpro_pane_toggle_mailbox_list"]);
        }
    }

    /**
     * The drawer closing, and where the keyboard lands when it does. By
     * its own ways out -- Escape, the backdrop, the close button -- it is
     * the button that opened it (`to: "toggle"`); after a pick it is the
     * list that pick filled, with the same button as the fallback. Off a
     * phone there is no drawer and nothing to do but the bookkeeping.
     */
    closeMailboxList({ to } = {}) {
        const wasOpen = this.panes.drawerOpen();
        this.panes.closeMailboxList();
        if (!wasOpen) {
            return;
        }
        this.focusAfterRender(to === "toggle"
            ? [".o_mailpro_pane_toggle_mailbox_list"]
            : [".o_mailpro_conversation_list_title", ".o_mailpro_pane_toggle_mailbox_list"]);
    }

    /** Escape is the drawer's way out from the keyboard. */
    onMailboxListKey(ev) {
        if (ev.key === "Escape" && this.panes.drawerOpen()) {
            ev.preventDefault();
            ev.stopPropagation();
            this.closeMailboxList({ to: "toggle" });
        }
    }

    /**
     * Close the composer on the way out, keeping whatever was typed.
     *
     * Leaving is not discarding: Discard still throws the answer away, and
     * every other way out of the composer -- another conversation, the step
     * back on a phone -- stores it as a draft instead. The count under the
     * mailbox is corrected; the list is not re-read, because the reader is
     * already on their way somewhere and a list that reorders under them is
     * worse than a number that waits for the next read.
     */
    async leaveComposer() {
        const stored = await this.composer.leave();
        if (stored) {
            this.notification.add(_t("Draft saved."), { type: "success" });
            await this.loadCounts(this.mailboxKey());
        }
        return stored;
    }

    /**
     * Discard, or Close on a stored draft: the pane goes back to reading.
     *
     * The button pressed leaves with the composer, so the keyboard is put on
     * the conversation's head, next to the Reply that comes back.
     */
    async discardComposer() {
        this.focusAfterRender([".o_mailpro_conversation_title", ".o_mailpro_new"]);
        if (this.composer.state.draftId) {
            await this.leaveComposer();
        } else {
            this.composer.close();
        }
    }

    /**
     * Open a conversation in the pane.
     *
     * `openMessageId` is the mail the reader clicked under the chevron. It is
     * seeded into `state.open` before the read, because `readConversation`
     * keeps what was already open and only falls back to the newest message
     * when nothing is -- so the mail you picked is the one that is unfolded
     * when the pane draws, and not the one at the top of the thread.
     */
    async select(conversation, { openMessageId = null } = {}) {
        // A reply belongs to the conversation it answers, and this is another
        // one, so the composer closes with it -- and what was typed into it
        // is kept as a draft on the conversation it was written for. Losing
        // an answer to a click on the list was the one thing this pane did
        // that nobody expected.
        await this.leaveComposer();
        this.state.selected = conversation;
        this.state.showRejected = false;
        this.improve.capture("conversation_opened", { folder: this.state.folder });
        // Nothing from the previous conversation stays under the new subject.
        this.state.conversation = EMPTY_CONVERSATION();
        this.state.activityIds = [];
        this.state.open = openMessageId ? { [openMessageId]: true } : {};
        this.state.quotes = {};
        this.state.details = {};
        this.split.clear();
        this.state.live = null;
        // The pane draws a skeleton until the read lands, never the empty
        // conversation it was just reset to.
        this.state.conversationLoading = true;
        if (conversation.live && !conversation.linked) {
            await this.readLiveMessage(conversation);
            return;
        }
        if (!conversation.draft_id) {
            // Beside the read, not after it: the dot goes in this frame, and
            // the server is told while the conversation is still on its way.
            this.markRead(conversation);
        }
        await this.readConversation();
    }

    /**
     * Opening a conversation reads it, the way every mail client means it.
     *
     * Asked on every open, not only when the row is drawn unread. The row
     * carries the mailbox's answer (`unread` on `search_conversations`); the
     * reader's own bell is a different question, and a conversation the
     * mailbox already calls read can still hold a notification for this
     * reader that opening it is meant to clear (ARCHITECTURE §9.18). The
     * server searches only what has to move, so on a read conversation with
     * no bell the call is one empty search and no write.
     *
     * Silent on failure. A dot that is a second out of date is not worth an
     * error over a conversation the reader has in front of them.
     */
    async markRead(conversation) {
        // The row and the header answer now. Only the rows under the chevron
        // wait, because which of those moved is the server's answer.
        const wasUnread = !!conversation.unread;
        this.setUnreadLocally(conversation, false);
        let result;
        try {
            result = await this.orm.silent.call(
                "pan.mail.conversation", "set_read", [], {
                    model: conversation.model,
                    res_id: conversation.res_id,
                    message_id: conversation.message_id,
                    mailbox_id: this.state.mailboxId,
                    read: true,
                });
        } catch (error) {
            console.warn("[Mail Pro] could not mark the conversation read", error);
            this.setUnreadLocally(conversation, wasUnread);
            return;
        }
        this.setUnreadLocally(conversation, false, result.message_ids);
        await this.recountAfterReadChange(result);
    }

    /**
     * The numbers beside the folders, after a read state changed.
     *
     * `set_read` answers with what it marked and not with new counts, so
     * when the counts can have moved they are asked again -- which is only
     * under a filter on read state, and only when something was marked.
     * Every other click leaves the mailbox list alone.
     */
    async recountAfterReadChange(result) {
        if (result && result.count && this.countsFollowReadState) {
            await this.reloadCounts();
        }
    }

    /** Recount every mailbox standing open in the mailbox list. */
    async reloadCounts() {
        await Promise.all(this.expandedKeys().map((key) => this.loadCounts(key)));
    }

    /** Is the open conversation one the mailbox still calls unread? */
    get selectedUnread() {
        return !!(this.state.selected && this.state.selected.unread);
    }

    /** What the one read-state button in the header says right now. */
    get readToggleLabel() {
        return this.selectedUnread ? _t("Mark read") : _t("Mark unread");
    }

    /**
     * Read and unread, from the conversation you have open.
     *
     * A toggle, because the button is the only place the click can answer.
     * Marking unread and then reading it again used to mean opening another
     * conversation and coming back, and the one button said "Mark unread"
     * over a conversation that already was: a second click that did nothing,
     * which is what a broken button looks like.
     *
     * The list is corrected here rather than by reloading it. A reload would
     * re-sort, lose the reader's place, and on the Unread filter make the
     * conversation they are reading jump into the list under them.
     */
    async toggleRead() {
        if (this.state.selected) {
            await this.setRead(this.state.selected, this.selectedUnread);
        }
    }

    /** Mark one conversation read or unread, open or not. */
    async setRead(conversation, read) {
        if (conversation.live) {
            await this.liveMark(conversation, read ? "read" : "unread");
            return;
        }
        // Answered in this frame, put back if the server says no: a click
        // people make fifty times a day should not wait on a round trip.
        const wasUnread = !!conversation.unread;
        this.setUnreadLocally(conversation, !read);
        let result;
        try {
            result = await this.orm.call("pan.mail.conversation", "set_read", [], {
                model: conversation.model,
                res_id: conversation.res_id,
                message_id: conversation.message_id,
                mailbox_id: this.state.mailboxId,
                read,
            });
        } catch (error) {
            console.warn("[Mail Pro] could not change the conversation's read state",
                         error);
            this.setUnreadLocally(conversation, wasUnread);
            return;
        }
        this.setUnreadLocally(conversation, !read, result.message_ids);
        await this.recountAfterReadChange(result);
    }

    /**
     * The row menu of a mail read live from your own mailbox: what Outlook
     * offers on the same message. No "Link to…": a mail Odoo does not have
     * is added with the button in the pane, and the matcher links it.
     */
    liveRowMenuItems(conversation) {
        const items = [
            { id: "open", label: _t("Open"), onSelected: () => this.pick(conversation) },
            {
                id: "read",
                label: conversation.unread ? _t("Mark read") : _t("Mark unread"),
                onSelected: () => this.setRead(conversation, conversation.unread),
            },
            {
                id: "flag",
                label: this.flagLabel(conversation),
                onSelected: () => this.toggleFlag(conversation),
            },
        ];
        if (this.state.folder !== "archive") {
            items.push({
                id: "archive",
                label: _t("Archive"),
                onSelected: () => this.archiveLive(conversation),
            });
        }
        return items;
    }

    flagLabel(conversation) {
        return conversation && conversation.flagged ? _t("Unflag") : _t("Flag");
    }

    /**
     * Read, unread, flag or unflag one live message, at the provider.
     *
     * The list is corrected in place, as `setRead` does for imported mail:
     * a reload would re-sort and lose the reader's place.
     */
    async liveMark(conversation, action, { silent = false } = {}) {
        const orm = silent ? this.orm.silent : this.orm;
        const reading = action === "read" || action === "unread";
        const change = reading
            ? { unread: action === "unread" }
            : { flagged: action === "flag" };
        const before = reading
            ? { unread: !!conversation.unread }
            : { flagged: !!conversation.flagged };
        // The row first, the provider after: this one goes through Outlook or
        // Gmail, which is the slowest round trip on the screen.
        this.applyLiveChange(conversation, change);
        try {
            await orm.call("pan.mail.conversation", "live_mark", [], {
                mailbox_id: this.state.mailboxId,
                provider_message_id: conversation.live_id,
                action,
            });
        } catch (error) {
            console.warn("[Mail Pro] could not mark the live message", action, error);
            this.applyLiveChange(conversation, before);
            return false;
        }
        return true;
    }

    /** One live row's dot or flag, on the list and in the header. */
    applyLiveChange(conversation, change) {
        for (const row of this.state.conversations) {
            if (this.sameConversation(row, conversation)) {
                Object.assign(row, change);
            }
        }
        if (this.state.selected
            && this.sameConversation(this.state.selected, conversation)) {
            Object.assign(this.state.selected, change);
        }
    }

    async toggleFlag(conversation) {
        await this.liveMark(conversation, conversation.flagged ? "unflag" : "flag");
    }

    /**
     * Archive one live message: Outlook's Archive button, on the same mail.
     *
     * It leaves this folder, so it leaves the list, and the pane with it
     * when it was the one open.
     */
    async archiveLive(conversation) {
        // Gone from the list at once, back in its place if the provider
        // refuses: the move is the slow part, not the decision.
        const rows = this.state.conversations;
        const wasOpen = this.state.selected
            && this.sameConversation(this.state.selected, conversation);
        this.state.conversations = rows.filter(
            (row) => !this.sameConversation(row, conversation));
        try {
            await this.orm.call("pan.mail.conversation", "live_mark", [], {
                mailbox_id: this.state.mailboxId,
                provider_message_id: conversation.live_id,
                action: "archive",
            });
        } catch (error) {
            this.improve.failed("live_archive", error);
            this.state.error = _t("Could not archive that email.");
            console.warn("[Mail Pro] live archive failed", error);
            this.state.conversations = rows;
            return;
        }
        if (wasOpen) {
            await this.leaveComposer();
            this.state.selected = null;
            this.state.live = null;
            this.state.conversation = EMPTY_CONVERSATION();
        }
    }

    /**
     * The dot on the row and the button in the header, without a reload.
     *
     * `messageIds` are the mails the server marked: all of them on read, only
     * the newest incoming one on unread (see `set_read`), so the rows under
     * the chevron follow exactly what the mailbox now says.
     */
    setUnreadLocally(conversation, unread, messageIds = []) {
        for (const row of this.state.conversations) {
            if (this.sameConversation(row, conversation)) {
                row.unread = unread;
            }
        }
        if (this.state.selected
            && this.sameConversation(this.state.selected, conversation)) {
            this.state.selected.unread = unread;
        }
        const marked = new Set(messageIds);
        for (const row of this.threadOf(conversation)) {
            if (marked.has(row.id)) {
                row.unread = unread;
            }
        }
    }

    /**
     * The mailbox a conversation's Odoo mail is read in.
     *
     * The folder's, except under a live row that Odoo already has. That
     * row is in your own mailbox because the provider says so; the copy
     * Odoo keeps came in through whichever mailbox imported it first --
     * a colleague's, or info@ -- and narrowing the read to yours found
     * none of it: the pane drew a subject, a Files count and no mail. So
     * it reads the record's mail wherever it arrived, the way door 1 does.
     */
    threadMailboxId(conversation) {
        return conversation?.live ? null : this.state.mailboxId;
    }

    /**
     * Read the open conversation, leaving on screen whatever is there.
     *
     * `select()` empties the pane before calling this, because another
     * conversation is coming. Everything else -- switching Mail to
     * Mail + notes, a reply that just went out -- is the *same* conversation
     * read again, and blanking it there is what made the pane flicker:
     * the header collapsed, the messages vanished, and the reader lost
     * which ones they had open. Here the old conversation stays up until the new
     * one arrives, and what was open stays open.
     */
    async readConversation({ openNewest = false } = {}) {
        const conversation = this.state.selected;
        if (!conversation) {
            return;
        }
        const seq = ++this.conversationSeq;
        this.conversationRequest?.abort?.();
        try {
            const data = await (this.conversationRequest = this.orm.call(
                "pan.mail.conversation", "read_conversation", [], {
                    model: conversation.model,
                    res_id: conversation.res_id,
                    message_id: conversation.message_id,
                    mailbox_id: this.threadMailboxId(conversation),
                    // Files and Activities are two other lists over the same
                    // conversation, so they read the mail thread underneath.
                    scope: this.state.tab === "all" ? "all" : "mail",
                }
            ));
            if (seq !== this.conversationSeq) {
                return;
            }
            // The attachments go into the mail store, which is where the
            // rest of the client reads them from, and this screen keeps
            // their ids.
            this.mailStore.insert(data.files?.store || {});
            this.state.conversation = data;
            // Keep the reader's place: a message that was open before this
            // read is still open after it, and one that is gone from this
            // reading takes its entry with it.
            const open = {};
            for (const message of data.messages) {
                if (this.state.open[message.id]) {
                    open[message.id] = true;
                }
            }
            const newest = data.messages[0];
            // The newest message is the one you came for. The rest of the
            // thread is context, one line each, a click away.
            if (newest && (openNewest || !Object.keys(open).length)) {
                open[newest.id] = true;
            }
            this.state.open = open;
            this.loadActivities(seq);
            this.loadFollowers();
        } catch (error) {
            if (seq !== this.conversationSeq) {
                return; // Aborted or overtaken by a newer read: not a failure.
            }
            this.improve.failed("conversation", error);
            if (seq === this.conversationSeq) {
                this.state.error = _t("Could not open that conversation.");
                this.state.errorReason = serverReason(error);
                this.loadRemedy(error);
            }
            console.warn("[Mail Pro] conversation failed to open", error);
        } finally {
            if (seq === this.conversationSeq) {
                this.conversationRequest = null;
                this.state.conversationLoading = false;
            }
        }
    }

    /**
     * The folder button's click: the mailbox is read off the button
     * (`data-mailbox`), see the note in the template. The parse lives here
     * because a template expression cannot name a global: Owl compiles
     * `Number(x)` to `ctx['Number'](x)`, which is not a function.
     */
    folderClicked(folderId, ev) {
        const mailbox = ev.currentTarget.dataset.mailbox;
        return this.setFolder(folderId, mailbox ? parseInt(mailbox, 10) : null);
    }

    /**
     * Open a folder. A folder belongs to the mailbox it sits under, so
     * clicking one in a mailbox you are not in switches mailbox and folder
     * in a single read rather than two.
     */
    async setFolder(folder, mailboxId) {
        this.leaveRecord();
        if (mailboxId !== undefined && mailboxId !== this.state.mailboxId) {
            this.state.mailboxId = mailboxId;
            // Opening a mailbox unfolds it: the folders are where you go next.
            this.state.expanded[this.mailboxKey()] = true;
            this.saveExpanded();
            this.saveMailbox();
        }
        this.state.folder = folder;
        this.closeMailboxList();
        // The search is a question about the folder you are in, so switching
        // folder keeps it: "linked to a contact" in Sent is a fair question,
        // and dropping it on every click is the thing that makes a search
        // bar feel like it undoes itself. Drafts live in another table, so
        // the filters over `mail.message` simply do not reach them -- only
        // the words somebody typed do.
        this.state.limit = PAGE;
        // Not recounted: the numbers are per mailbox and search, and
        // another folder of the same mailbox changes neither.
        await this.refresh({ counts: false });
    }

    /** Fold a mailbox away, or open it, without leaving the one you are in. */
    async toggleMailbox(mailboxId) {
        const key = this.mailboxKey(mailboxId);
        this.state.expanded[key] = !this.state.expanded[key];
        this.saveExpanded();
        if (this.state.expanded[key] && !this.state.counts[key]) {
            await this.loadCounts(key);
        }
    }

    isExpanded(mailboxId) {
        return !!this.state.expanded[this.mailboxKey(mailboxId)];
    }

    /** The folder counts of one mailbox, loaded when it is unfolded. */
    async loadCounts(key) {
        const seq = this.listSeq;
        try {
            const counts = await this.orm.call(
                "pan.mail.conversation", "folder_counts", [], {
                    mailbox_id: key || null,
                    ...this.searchArgs(),
                    in_a_mailbox: !key && this.showAllMailboxes,
                });
            // A list read that recounted since this was asked brought newer
            // numbers, under a search this answer may not know about.
            if (this.countedSeq <= seq) {
                this.state.counts[key] = counts;
            }
        } catch (error) {
            // A mailbox list that cannot count is a mailbox list without numbers, not an
            // error banner over the mail somebody is reading.
            console.warn("[Mail Pro] folder counts failed", error);
            this.state.counts[key] = [];
        }
    }

    folderIcon(folder) {
        return FOLDER_ICONS[folder.id] || "fa-folder-o";
    }

    foldersFor(mailboxId) {
        const folders = this.state.counts[this.mailboxKey(mailboxId)] || [];
        if (!this.isLiveMailbox(mailboxId)) {
            return folders;
        }
        // A live folder carries no number. The one the counts hold is what
        // Odoo imported, which is not what this folder lists, and the
        // provider's own would be a call per unfolded mailbox on every click.
        const live = folders.map((folder) => LIVE_FOLDERS.includes(folder.id)
            ? { ...folder, count: 0, capped: false }
            : folder);
        // Nothing to draw under a mailbox whose counts are not in yet: the
        // two extra folders would stand alone over an empty list.
        return live.length
            ? live.concat(LIVE_ONLY_FOLDERS.map(
                (folder) => ({ ...folder, kind: "folder", count: 0, capped: false })))
            : live;
    }

    /** Open another mailbox, from the mailbox list. Folders are per mailbox. */
    async setMailbox(mailboxId) {
        this.closeMailboxList();
        if (mailboxId === this.state.mailboxId) {
            return;
        }
        this.leaveRecord();
        this.state.mailboxId = mailboxId;
        // Opening a mailbox unfolds it: the folders are where you go next.
        this.state.expanded[this.mailboxKey()] = true;
        this.saveExpanded();
        this.saveMailbox();
        // The folder and the search carry over. Every mailbox has the same
        // folders, and landing back in Inbox on every switch loses the one
        // thing somebody switching mailboxes is usually doing: working one
        // view across all of them. Archive and
        // Deleted do not, which only your own mailbox has: from there, another
        // mailbox opens on its Inbox.
        if (LIVE_ONLY_FOLDERS.some((folder) => folder.id === this.state.folder)
            && !this.isLiveMailbox(mailboxId)) {
            this.state.folder = "inbox";
        }
        this.state.limit = PAGE;
        await this.refresh();
        // A mailbox the reader just opened is one whose dots are worth being
        // right. Throttled server-side, so switching back and forth is free.
        this.refreshReadState();
    }

    /**
     * What the search bar is asking for, as the two arguments every read of
     * the list takes.
     *
     * The domain is the whole of it, bar one thing a domain cannot say:
     * Drafts are a table of their own, so a domain over `mail.message`
     * means nothing to them; what does carry across is the words somebody
     * typed, which is every text facet in the bar.
     */
    searchArgs() {
        return {
            domain: this.searchModel.domain,
            search: this.searchText(),
        };
    }

    /** What the reader typed, as one string: the bar's text facets. */
    searchText() {
        const typed = this.searchModel.facets
            .filter((facet) => facet.type === "field")
            .flatMap((facet) => facet.values);
        return typed.join(" ") || null;
    }

    /**
     * The search changed: a word typed, a facet removed, a filter picked.
     *
     * Back to the whole mailbox and to the first page, because a search is a
     * question about a mailbox rather than about the record door 1 opened on.
     */
    async onSearch() {
        this.leaveRecord();
        this.state.limit = PAGE;
        await this.refresh();
    }

    /**
     * Leave door 1's narrowing, without reading anything: every caller is on
     * its way to a read of its own.
     *
     * The mailbox comes back with it. The door opened the Inbox on every
     * mailbox the reader may see, which is right for one record's mail and
     * wrong for the folder they just clicked.
     */
    leaveRecord() {
        if (!this.state.record) {
            return;
        }
        this.state.record = null;
        if (!this.state.mailboxId) {
            this.state.mailboxId = this.defaultMailboxId;
        }
    }

    /** The way back to the whole mailbox, from the narrowed list's header. */
    async showWholeMailbox() {
        this.leaveRecord();
        this.state.limit = PAGE;
        await this.refresh();
    }

    /**
     * The next page, under the rows already on screen.
     *
     * Asked from where the list ends and not from the top again: a fourth
     * page that re-reads the first three draws every row the reader has
     * scrolled past a fourth time. The counts are not asked at all, because
     * a longer list is the same mailbox. `limit` still grows with the
     * screen, so a later re-read of the list -- a reply going out -- keeps
     * its length instead of cutting it back to one page.
     *
     * Not while the list is being re-read: the rows would be appended to a
     * list about to be replaced, or twice to the same one.
     */
    async loadMore() {
        if (this.state.loading || this.state.loadingMore || this.isLive) {
            return;
        }
        const seq = this.listSeq;
        this.state.loadingMore = true;
        try {
            const rows = await this.orm.call(
                "pan.mail.conversation", "search_conversations", [], {
                    ...this.listArgs(),
                    limit: PAGE,
                    offset: this.state.conversations.length,
                });
            if (seq !== this.listSeq) {
                return; // The list was re-read meanwhile; these rows are its old shape.
            }
            this.state.conversations.push(...rows);
            this.state.limit += PAGE;
            this.state.hasMore = rows.length >= PAGE;
        } catch (error) {
            this.improve.failed("conversation_list", error);
            console.warn("[Mail Pro] the next page of conversations failed", error);
        } finally {
            this.state.loadingMore = false;
        }
    }

    // --------------------------------------------------------------- render

    /**
     * A new mail is open in the pane. The composer is what says so: Discard
     * closes it without a word to anyone else, so `state.compose` alone
     * outlives the mail it describes.
     */
    get composingNew() {
        return Boolean(this.state.compose)
            && this.composer.state.open
            && this.composer.state.mode === "new";
    }

    /**
     * Any mail or note being written. While one is, its Send is the one
     * primary button on the screen and New Email steps back to secondary.
     */
    get composing() {
        return Boolean(this.composer.state.open);
    }

    get selectedRecord() {
        // A new mail is written on a record that is picked, not read: the
        // conversation behind the pane is still the one that was open, and
        // its record is not the one this mail is about. The pick wins for as
        // long as the new mail is open.
        if (this.composingNew) {
            const compose = this.state.compose;
            return {
                model: compose.model,
                res_id: compose.res_id,
                name: compose.label,
                model_label: compose.model_label,
            };
        }
        const chips = this.state.conversation.records || [];
        return chips.length ? chips[0] : null;
    }

    // Which panes are in the DOM. A folded pane stays, at no width, so the
    // fold can animate: `panes.folded(name)` says which ones are folded, and
    // these say which ones exist at all. Wide: all four. Narrow: all four,
    // the conversation and the record taking turns in the third column.
    // Small: one at a time -- the list or the conversation, the record over
    // either, and the mailbox list as a drawer over whichever is open.
    //
    // Zoom takes nothing out. The record slides over the other three rather
    // than replacing them, so they stay where they were, covered and inert,
    // and the way back reveals the screen instead of rebuilding it.

    /** On a phone, the conversation has the screen once there is one. */
    get conversationOpen() {
        return this.panes.state.stage === "conversation"
            && Boolean(this.state.selected || this.composer.state.open);
    }

    get showConversationList() {
        const panes = this.panes.state;
        return !panes.small || !this.conversationOpen;
    }

    get showConversation() {
        const panes = this.panes.state;
        return !panes.small || this.conversationOpen;
    }

    /**
     * On a phone the record waits off the glass to the right, already
     * loaded, while its conversation is open: a finger swiping left brings
     * it in from there, and so does the button. Mounting it at the press
     * made the slide play over a blank pane and a form being built.
     */
    get showOdooRecord() {
        const panes = this.panes.state;
        return panes.zoom || panes.zoomLeaving || !panes.small || this.showOdooRecordButton;
    }

    /**
     * The record, on a phone, where no pane for it fits: a button in the
     * conversation head that gives it the whole screen, and the screen's own
     * "Back to the Inbox" brings the conversation back. A tablet needs no
     * button: the record's divider is the strip that swaps it in.
     */
    get showOdooRecordButton() {
        const panes = this.panes.state;
        return panes.small && !panes.zoom && Boolean(this.state.selected) && !this.state.live;
    }

    /**
     * What the conversation is linked to, on a phone: the top of the record
     * pane rather than the head of the conversation, so the conversation is
     * the mail and nothing else. Also when there is no record yet -- linking
     * one is then the reason to go there.
     */
    get showPhoneLink() {
        return this.panes.state.small && Boolean(this.state.selected) && !this.state.live;
    }

    /** Where the root of the screen says what a phone is doing. */
    get rootClass() {
        const panes = this.panes.state;
        return {
            o_mailpro_small: panes.small,
            o_mailpro_narrow: panes.narrow,
            o_mailpro_can_link: this.state.canLink,
            o_mailpro_touring: this.tour.touring(),
            // Reading on a phone: the bar with the search, the mailboxes and
            // New email belongs to the list, and the mail gets its height.
            o_mailpro_reading: panes.small && (this.conversationOpen || panes.zoom),
        };
    }

    showOdooRecordScreen() {
        if (!this.panes.state.zoom && this.showOdooRecordButton) {
            // The button pressed leaves with the conversation's head, so the
            // keyboard lands on the record's name once it is on screen.
            this.focusNewPane(".o_mailpro_odoo_record_name");
            this.toggleZoom();
        }
    }

    /**
     * Expand, and the way back. The record does not replace the screen, it
     * slides over it, so it has to be told where it starts: the left edge of
     * its own pane, inside the pane row. Only the browser knows that -- three
     * of the widths in front of it are widths the reader dragged -- so it is
     * measured at the press rather than computed from the stored numbers,
     * which would have to add up the folds and the dividers as well.
     *
     * With no record pane in flow -- a phone, where the fourth pane is only
     * ever the whole screen -- it comes in from the edge instead.
     */
    toggleZoom(swipedFrom = 0) {
        if (this.panes.state.zoom) {
            // On a phone the record pane leaves with the button that was
            // pressed; the conversation's head is where the reader is back.
            this.focusNewPane(".o_mailpro_conversation_title");
            // The way back retraces the way in, from where a finger let go.
            this.panes.toggleZoom(undefined, Number(swipedFrom) || 0);
            return;
        }
        const row = this.panesRef.el;
        if (!row) {
            this.panes.toggleZoom();
            return;
        }
        const box = row.getBoundingClientRect();
        const record = row.querySelector(".o_mailpro_odoo_record");
        this.panes.toggleZoom(record ? record.getBoundingClientRect().left - box.left : box.width);
    }

    // ----------------------------------------------------------- the tabs

    /**
     * The strip itself. One control with four positions rather than a toggle
     * plus a tab bar: two pieces of chrome over one pane is chrome competing
     * with content.
     */
    get TABS() {
        return [
            { id: "mail", label: _t("Mail") },
            { id: "all", label: _t("Mail + notes") },
            { id: "files", label: _t("Files") },
            { id: "activities", label: _t("Activities") },
        ];
    }

    /**
     * The four readings of one conversation.
     *
     * Mail and Mail + notes are the same list read twice, so switching between
     * them re-reads the conversation. Files and Activities came down with it, so
     * they cost nothing to open and their counts do not move when you do.
     */
    async setTab(tab) {
        if (tab === this.state.tab) {
            return;
        }
        const reread = (tab === "all") !== (this.state.tab === "all");
        this.state.tab = tab;
        this.improve.capture("tab_opened", { tab });
        try {
            browser.localStorage.setItem(TAB_KEY, tab);
        } catch {
            // A tab nobody can store is still a tab you can open today.
        }
        if (reread && this.state.selected) {
            // In place: the same conversation read another way is not a
            // reason to empty the pane and draw it again.
            await this.readConversation();
        }
    }

    /**
     * Which of the two writing actions this tab carries.
     *
     * One per tab, and each in the tab that shows what it produces: a reply
     * is correspondence and lands in Mail, a note is not and lands in
     * Mail + notes. Both on every tab meant a note written in Mail vanished on
     * save and a reply sent from Files landed on a screen that shows no mail
     * at all.
     */
    get canReply() {
        return this.state.tab === "mail" && this.canPost;
    }

    get canLogNote() {
        return this.state.tab === "all" && this.canPost;
    }

    /**
     * Whether this reader may post on the conversation's record at all.
     * Reading a record's mail is not writing on it, and a Send that finds
     * out afterwards is an error over an answer that is gone. The server
     * says so with the conversation; until it has, the buttons stay.
     */
    get canPost() {
        return !!this.state.selected?.model && this.state.conversation.can_post !== false;
    }

    /** The server said no to posting here, on a tab that would carry Reply
     * or Log note: one line says so where the button would be. */
    get cannotPost() {
        return !!this.state.selected?.model && this.state.conversation.can_post === false
            && ["mail", "all"].includes(this.state.tab);
    }

    /** The number beside a tab, drawn only when there is one. */
    tabCount(tab) {
        if (tab === "files") {
            return this.fileIds.length;
        }
        if (tab === "activities") {
            return (this.state.conversation.activities || []).length;
        }
        return 0;
    }

    // --------------------------------------------------------- the files

    /** The order the server read them in, newest first. */
    get fileIds() {
        return this.state.conversation.files?.ids || [];
    }

    /**
     * The attachments themselves, out of the mail store.
     *
     * The store is where Odoo keeps an attachment, and holding a second copy
     * of one here is how the two drift: an upload, a delete or a rename in
     * another part of the client updates the store and nothing else. So this
     * screen keeps the ids and asks the store for the records.
     */
    get files() {
        return this.fileIds
            .map((id) => storeModel(this.mailStore, "Attachment", "ir.attachment").get(id))
            .filter(Boolean);
    }

    /**
     * The conversation's record as the mail store knows it: the conversation the
     * chatter would have drawn. An upload lands on it, and its followers are
     * the people Odoo notifies about this record.
     */
    get recordThread() {
        const record = this.selectedRecord;
        return record
            ? threadModel(this.mailStore).insert({ model: record.model, id: record.res_id })
            : null;
    }

    /** The record an upload lands on: the one the chatter would have used. */
    get uploadThread() {
        return this.recordThread;
    }

    // ------------------------------------------------------- the followers

    /**
     * Who Odoo notifies about this record, from the same request the chatter
     * makes: the count on the button, whether you are one of them, and the
     * read and write access the list needs to offer Add Followers.
     */
    loadFollowers() {
        fetchThread(this.recordThread, ["followers"]);
    }

    /** The wizard closed: whoever it added is on the list now. */
    onAddFollowers() {
        this.loadFollowers();
    }

    /**
     * Follow, Unfollow or an edited subscription. The subscribe routes answer
     * with the new follower data themselves, so a re-read here would only
     * race the answer that is already on its way; the list just closes.
     */
    onFollowerChanged() {
        this.followerListDropdown.close();
    }

    /** Delete, through Odoo's own route. The dialog is the list's own. */
    async unlinkAttachment(attachment) {
        // The id first: after the delete the record is gone from the store,
        // and asking a deleted record what it was is how a row survives its
        // own removal.
        const id = attachment.id;
        await this.attachmentUploader.unlink(attachment);
        this.state.conversation.files.ids = this.fileIds.filter((other) => other !== id);
    }

    /**
     * Attach a file to the conversation's record.
     *
     * The same upload the chatter does, so the file lands on the record and
     * is there for everybody who opens it -- not in a store of our own.
     */
    async onFileUploaded(data) {
        const thread = this.uploadThread;
        if (!thread) {
            return;
        }
        const attachment = await this.attachmentUploader.uploadData(data, { thread });
        if (attachment && !this.fileIds.includes(attachment.id)) {
            this.state.conversation.files.ids = [attachment.id, ...this.fileIds];
        }
    }

    // ------------------------------------------------------ the follow-ups

    /**
     * Put this conversation's activities in the mail store.
     *
     * `read_conversation` answers with the rows the tab count needs; Odoo's
     * activity card needs the record the chatter draws from, which is what
     * the store payload holds (`activity_store`, which asks the series'
     * own formatter). It is the same shape Odoo's own activity
     * popover makes, ACLs and all, so the ids are the only thing we add.
     */
    async loadActivities(seq) {
        const ids = (this.state.conversation.activities || []).map((row) => row.id);
        if (!ids.length) {
            return;
        }
        // The same conversation read another way carries the same follow-ups,
        // so a tab switch does not pay for this call twice.
        const known = this.state.activityIds;
        if (known.length === ids.length && ids.every((id, i) => known[i] === id)) {
            return;
        }
        const data = await this.orm.silent.call("pan.mail.conversation", "activity_store", [ids]);
        if (seq === this.conversationSeq) {
            this.mailStore.insert(data);
            this.state.activityIds = ids;
        }
    }

    /** The store records behind this conversation's activities, soonest first. */
    get activities() {
        const ids = new Set(this.state.activityIds);
        return storeRecords(storeModel(this.mailStore, "Activity", "mail.activity"))
            .filter((activity) => ids.has(activity.id))
            .sort((a, b) => compareDatetime(a.date_deadline, b.date_deadline) || a.id - b.id);
    }

    /**
     * Which record this follow-up sits on, and only when that is a question.
     *
     * The chatter never asks it: everything it lists belongs to the record it
     * hangs under. A conversation can have reached a lead and a contact both,
     * and then "call back" without a name on it is half an instruction.
     */
    activityRecordName(activity) {
        const rows = this.state.conversation.activities || [];
        if (new Set(rows.map((row) => `${row.model},${row.res_id}`)).size < 2) {
            return "";
        }
        return (rows.find((row) => row.id === activity.id) || {}).record_name || "";
    }

    /**
     * An activity changed under us. Re-read the conversation, counts and all,
     * in place: `select()` would blank the pane and close what was open for
     * a change to one card.
     */
    onActivityChanged() {
        if (this.state.selected) {
            this.readConversation();
        }
    }

    // --------------------------------------------------------- the stack

    isOpen(message) {
        return !!this.state.open[message.id];
    }

    toggleMessage(message) {
        this.state.open[message.id] = !this.state.open[message.id];
    }

    toggleQuote(message) {
        this.state.quotes[message.id] = !this.state.quotes[message.id];
    }

    /**
     * The header the way Outlook draws it: To and Cc on one line under the
     * sender, and the whole block -- From with its address, To, Cc, the full
     * date -- one click further. Folded by default, because "who was on
     * this" is a question asked on one mail in ten and the answer is four
     * lines tall.
     */
    showDetails(message) {
        return !!this.state.details[message.id];
    }

    toggleDetails(message) {
        this.state.details[message.id] = !this.state.details[message.id];
    }

    /** `Name <address>`, or whichever half the message has. */
    fromLine(message) {
        if (message.author && message.author_email
                && message.author !== message.author_email) {
            return `${message.author} <${message.author_email}>`;
        }
        return message.author || message.author_email || "";
    }

    hasQuote(message) {
        return !!this.parts(message).quote;
    }

    visibleBody(message) {
        // `mail.message.body` is an Html field and the framework sanitizes it
        // on write; every provider body enters through `message_post`. This is
        // the same trust the chatter itself extends to that column, and the
        // split below only moves nodes -- it never adds any.
        return markup(this.parts(message).body);
    }

    quotedBody(message) {
        return markup(this.parts(message).quote);
    }

    /**
     * The body of a live message.
     *
     * The only body on this screen that never passed through `message_post`,
     * so `read_live_message` runs Odoo's own `html_sanitize` over it before
     * it leaves the server -- the same call the Html field makes on write.
     * Rendering a provider's HTML unsanitized in an Odoo session is a mail
     * from anybody running script as the reader.
     */
    safeBody(body) {
        return markup(body || "");
    }

    /**
     * Load the remote images the server held back, for this message only.
     *
     * The body is parsed inertly (a DOMParser document fetches nothing), each
     * held attribute is put back, and the split is redone on the new body.
     * Nothing is remembered: the next read of this mail holds them again.
     */
    showImages(message) {
        const doc = new DOMParser().parseFromString(message.body || "", "text/html");
        const held = HELD_ATTRIBUTES.map((name) => `[data-pan-${name}]`).join(", ");
        for (const element of doc.body.querySelectorAll(held)) {
            for (const name of HELD_ATTRIBUTES) {
                const key = `data-pan-${name}`;
                if (element.hasAttribute(key)) {
                    element.setAttribute(name, element.getAttribute(key));
                    element.removeAttribute(key);
                }
            }
        }
        this.split.delete(message.id);
        message.body = doc.body.innerHTML;
        message.blocked_images = 0;
    }

    /** The one line a collapsed message shows, taken from what was written. */
    snippet(message) {
        return this.parts(message).text.slice(0, 200);
    }

    /**
     * A mail body, split into what this person wrote and what they quoted.
     *
     * Every client marks the history it pasted under a reply, and each one
     * marks it differently; the markers below are what the four clients our
     * customers write to us from actually emit. A body with none of them is
     * all reply, which is the right answer for a first mail.
     *
     * The cut is the first marker in document order, plus everything after it
     * among its own siblings. Trailing content above that level stays visible,
     * which is the harmless way to be wrong: a stray line of signature shows,
     * rather than a reply disappearing into a fold.
     */
    parts(message) {
        const cached = this.split.get(message.id);
        if (cached) {
            return cached;
        }
        const doc = new DOMParser().parseFromString(message.body || "", "text/html");
        const marker = doc.body.querySelector(QUOTE_MARKERS);
        let quote = "";
        if (marker) {
            const folded = doc.createElement("div");
            let node = marker;
            while (node) {
                const next = node.nextSibling;
                folded.appendChild(node);
                node = next;
            }
            quote = folded.innerHTML;
            if (!(doc.body.textContent || "").trim()) {
                // A forward is all quote and nothing written. Folding it
                // leaves an empty card with a "..." under it, so a message
                // that is only history is shown as its own body.
                doc.body.innerHTML = quote;
                quote = "";
            }
        }
        const parsed = {
            body: doc.body.innerHTML,
            quote,
            text: (doc.body.textContent || "").split(/\s+/).join(" ").trim(),
        };
        this.split.set(message.id, parsed);
        return parsed;
    }

    /** The author's own picture, which is what makes a stack scannable. */
    avatar(message) {
        return `/web/image/res.partner/${message.author_id}/avatar_128`;
    }

    /** The same picture for the list, from the contact the conversation is with. */
    partnerAvatar(conversation) {
        return `/web/image/res.partner/${conversation.partner_id}/avatar_128`;
    }

    initials(name) {
        const words = (name || "").split(/\s+/).filter(Boolean);
        if (!words.length) {
            return "?";
        }
        const first = words[0][0];
        const last = words.length > 1 ? words[words.length - 1][0] : "";
        return (first + last).toUpperCase();
    }

    /** The date column, in the reader's own timezone and shortened by age. */
    day(value) {
        if (!value) {
            return "";
        }
        const when = deserializeDateTime(value);
        const now = when.constructor.now();
        if (when.hasSame(now, "day")) {
            return when.toFormat("HH:mm");
        }
        if (now.diff(when, "days").days < 7) {
            return when.toFormat("ccc HH:mm");
        }
        return when.toFormat("d LLL");
    }

    /** The whole stamp, for the title attribute. */
    fullDate(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : "";
    }

    messageCount(count) {
        return count === 1 ? _t("1 message") : _t("%s messages", count);
    }

    /** The folder the list is showing, for the header over it. */
    get folderLabel() {
        if (this.state.record) {
            // Arrived through door 1: the list is one record's mail, so the
            // header says which record and not which folder.
            return this.state.record.name || _t("This record");
        }
        const folders = this.foldersFor();
        return (folders.find((e) => e.id === this.state.folder) || {}).name || "";
    }

    /** Is the search bar asking for anything? The empty state reads it. */
    get searching() {
        return this.searchModel.facets.length > 0;
    }

    folderCount(folder) {
        return folder.capped ? `${folder.count}+` : `${folder.count}`;
    }

    /**
     * What a search that found nothing actually looked at.
     *
     * A folder is one mailbox or all of them, and "try another mailbox" is
     * advice that makes no sense once the search already covered every one.
     */
    get searchScope() {
        return this.spansMailboxes
            ? _t("The search covers every mailbox you can read. Clear it to see the folder again.")
            : _t("The search covers this mailbox. Try another one, or clear it.");
    }

    /**
     * Reply through Odoo's own composer, not one of ours.
     *
     * It already carries this module's "Send From" dropdown, the followers,
     * the templates and the attachment handling, and `message_post` is what
     * files the reply on the record and threads it. A composer of our own
     * would be a second implementation of all of that, drifting from the day
     * it shipped. It opens in the conversation pane -- see `use_composer.js`
     * for what that costs and what it buys.
     */
    reply() {
        const conversation = this.state.selected;
        if (!this.canReply) {
            return;
        }
        this.composer.open({
            default_model: conversation.model,
            // 19.0 refuses `default_res_id` by name: the composer takes a
            // list, because it also composes in batch.
            default_res_ids: [conversation.res_id],
            default_composition_mode: "comment",
            default_subtype_xmlid: "mail.mt_comment",
            // Send from the mailbox this conversation arrived on, not from
            // the folder being read. Under All mailboxes the folder has no
            // mailbox at all, and letting `_resolve_route()` choose then
            // answers a customer from an address they never wrote to. The
            // composer drops it again if this person may not send from it and
            // falls back to their own default.
            // The pane holds the whole record's thread, so the newest turn
            // from their side may have reached a colleague's mailbox: the
            // reply answers from that one.
            default_x_send_from_mailbox_id:
                this.newestIncoming()?.mailbox_id
                || conversation.mailbox_id || this.state.mailboxId || false,
            // The chatter fills "To" from the record's suggested recipients;
            // the composer itself fills nothing, and since 18.2 the customer
            // is no longer a follower by default. A reply with an empty "To"
            // reaches nobody, so the person who wrote last from their side
            // goes in.
            default_partner_ids: this.replyRecipients(conversation),
            // The message being answered. The composer takes its subject from
            // it, and `message_post` threads the reply under it, so the
            // customer's client files the answer in the same thread. Without
            // it the subject is the record's name and the mail arrives as a
            // new conversation.
            default_parent_id: this.newestIncoming()?.id || false,
        });
    }

    /**
     * A new mail, on a record picked first.
     *
     * The same composer, in the same pane, as a reply: one place on this
     * screen writes mail, and a dialog over the Inbox was a second one to
     * keep in step with it. The pane has nothing to show behind a new mail,
     * so the head names the record instead of a subject, and the rest of the
     * screen stays where it was.
     *
     * The record is not optional. This module files mail on documents -- a
     * mail sent from here with no record behind it is mail on no document,
     * which nobody but its author can read, arriving by our own hand. So the same
     * dialog linking uses asks the same two questions, in the same two
     * searchable steps, and the composer only opens once both are answered.
     * One dialog for "where does this mail belong" is one thing to learn.
     */
    newEmail() {
        this.dialog.add(LinkDialog, {
            title: _t("New email to"),
            newMail: true,
            onSelect: (model, resId, label, modelLabel) =>
                this.composeOn(model, resId, label, modelLabel),
        });
    }

    /** The pane composer, on the record just picked. */
    async composeOn(model, resId, label, modelLabel) {
        // The pane is hidden while the record has the screen to itself.
        if (this.panes.state.zoom) {
            this.panes.toggleZoom();
        }
        this.panes.showConversation();
        this.state.compose = {
            model,
            res_id: resId,
            label: label || "",
            model_label: modelLabel || "",
        };
        // The record's own contact, the way a reply takes the last sender:
        // the composer fills "To" from nothing by itself, and a new mail that
        // opens addressed to nobody is a mail that is sent to nobody.
        const partnerIds = await this.orm.call(
            "pan.mail.conversation", "new_mail_recipients", [model, resId]
        );
        this.composer.open({
            default_model: model,
            default_res_ids: [resId],
            default_composition_mode: "comment",
            default_subtype_xmlid: "mail.mt_comment",
            // Send from the mailbox being read, when one is selected in the
            // mailbox list. The composer drops it again if this person may not send
            // from it and falls back to their own default.
            default_x_send_from_mailbox_id: this.state.mailboxId || false,
            default_partner_ids: partnerIds,
        }, "new");
    }

    /**
     * It went out: show it in the conversation, and recount the folders.
     *
     * Each of the two is written from the tab that shows it -- a reply in
     * Mail, a note in Mail + notes -- so what was just written is on screen
     * without leaving the tab, and it is the message that opens.
     */
    async onReplySent() {
        this.improve.capture("reply_sent", { mode: this.composer.state.mode });
        // Said out loud, the way "Draft saved." is: the button that was
        // pressed is gone with the composer, and the message appearing in
        // the thread is something a screen reader is never told about.
        const mode = this.composer.state.mode;
        if (mode !== "reply") {
            this.notification.add(
                mode === "note" ? _t("Note logged.") : _t("Email sent."), { type: "success" });
        }
        // Send left with the composer; the conversation's head is what the
        // keyboard goes back to, or New email when a new mail leaves no head.
        this.focusAfterRender([".o_mailpro_conversation_title", ".o_mailpro_new"]);
        if (this.composer.state.mode === "new") {
            // A new mail belongs to no open thread. The list is re-read, and
            // the mail shows up there if it landed in the folder on screen.
            this.state.compose = null;
            await this.refresh({ keepSelection: true });
            return;
        }
        // The conversation and the list are two reads that do not wait on
        // each other.
        await Promise.all([
            this.readConversation({ openNewest: true }),
            this.refresh({ keepSelection: true }),
        ]);
        if (mode === "reply") {
            // Read off the row it made: a reply still in the mail queue
            // wears Sending, and a toast saying "sent" beside it is two
            // answers at once.
            this.notification.add(
                this.newestSending() ? _t("Sending.") : _t("Email sent."), { type: "success" });
        }
    }

    /** Whether the newest mail of the open conversation is still queued. */
    newestSending() {
        const messages = this.state.conversation?.messages || [];
        let newest = null;
        for (const message of messages) {
            if (!newest || message.id > newest.id) {
                newest = message;
            }
        }
        return Boolean(newest?.sending);
    }

    /**
     * The send raised. Odoo's error dialog says why; the screen is read
     * again so a reply that was posted shows as not sent, and nothing says
     * "sent".
     */
    async onReplyFailed() {
        if (this.composer.state.mode === "new" || !this.state.selected) {
            this.state.compose = null;
            await this.refresh({ keepSelection: true });
            return;
        }
        await Promise.all([
            this.readConversation({ openNewest: true }),
            this.refresh({ keepSelection: true }),
        ]);
    }

    /**
     * An internal note, in the same composer and the same pane as the reply.
     *
     * The record pane no longer carries a chatter, so this is where a note
     * gets written. No recipients and no parent: a note reaches the record's
     * followers through Odoo's own note subtype and threads nothing outwards.
     * A recipient row on a note is what makes people believe a note is a
     * mail, and the subtype is the whole difference between the two.
     */
    logNote() {
        const conversation = this.state.selected;
        if (!this.canLogNote) {
            return;
        }
        this.composer.open({
            default_model: conversation.model,
            default_res_ids: [conversation.res_id],
            default_composition_mode: "comment",
            default_subtype_xmlid: "mail.mt_note",
        }, "note");
    }

    // ------------------------------------------------------------- drafts

    /** The unsent answers on the open conversation. Yours, and only yours. */
    get drafts() {
        return this.state.conversation.drafts || [];
    }

    /**
     * Whether the open composer can be put away rather than sent.
     *
     * Not on a note. A note is two lines to the record's followers and it is
     * written in one sitting; a Drafts folder that fills up with half-written
     * notes is a second inbox for something that was never mail.
     */
    get canSaveDraft() {
        return this.composer.state.open && this.composer.state.mode !== "note";
    }

    /**
     * Open a stored draft: its conversation behind it, its words in the pane.
     *
     * The conversation first, so the pane the composer sits in is the thread
     * the draft answers rather than an empty one. Then the composer, on the
     * defaults the draft hands back -- the same subject, recipients and files
     * it was saved with.
     */
    async continueDraft(row) {
        await this.select(row);
        await this.openDraft(row.draft_id);
    }

    /**
     * The composer is made on the server and the pane mounts its form on it.
     *
     * Not opened empty on `default_` values: the composer recomputes its own
     * body and subject while it mounts, so a draft handed over that way is
     * gone before anybody sees it -- which is exactly what the browser check
     * caught. `open_composer` creates the wizard, where the ORM protects the
     * values it was created with, and the form has only to display it.
     */
    async openDraft(draftId) {
        try {
            const composerId = await this.orm.call(
                "pan.mail.draft", "open_composer", [draftId]);
            if (!composerId) {
                // Without an id the form would open on a new, empty composer
                // and look like a draft that lost its words. Say so instead.
                throw new Error("pan.mail.draft.open_composer returned nothing");
            }
            this.composer.open({}, "reply", draftId, composerId);
        } catch (error) {
            this.improve.failed("draft", error);
            this.notification.add(_t("Could not open that draft."), { type: "danger" });
            console.warn("[Mail Pro] draft failed to open", error);
        }
    }

    /**
     * Throw a draft away.
     *
     * The one thing on this screen that destroys something nobody can get
     * back -- there is no Trash for a draft -- so it is the one thing that
     * asks first. Odoo's own confirmation dialog, because a dialog of ours
     * would be a second one to keep in step with it.
     */
    deleteDraft(draftId) {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Delete this draft"),
            body: _t("The text is not kept anywhere else."),
            confirmLabel: _t("Delete"),
            confirm: () => this.discardDraft(draftId),
            cancel: () => {},
        });
    }

    async discardDraft(draftId) {
        await this.orm.call("pan.mail.draft", "discard_draft", [draftId]);
        if (this.composer.state.draftId === draftId) {
            this.composer.close();
        }
        await Promise.all([this.readConversation(), this.refresh({ keepSelection: true })]);
    }

    /**
     * It was put away: the card above the thread, and the Drafts count.
     *
     * A new mail has no conversation behind it, so there is nothing to
     * re-read and the line in the corner is the whole feedback. The folder is
     * recounted either way, because that is where the draft went.
     */
    async onDraftSaved() {
        this.state.compose = null;
        this.notification.add(_t("Draft saved."), { type: "success" });
        this.focusAfterRender([".o_mailpro_conversation_title", ".o_mailpro_new"]);
        await Promise.all([this.readConversation(), this.refresh({ keepSelection: true })]);
    }

    /**
     * A follow-up with a date on it is a `mail.activity` on the record.
     *
     * Odoo's own scheduler, so the activity lands in the Activities clock the
     * rest of the database reads. This module has never kept a queue of its
     * own and this is not the place to start one.
     */
    async scheduleActivity() {
        const record = this.selectedRecord;
        if (!record) {
            return;
        }
        await this.mailStore.scheduleActivity(record.model, [record.res_id]);
        this.onActivityChanged();
    }

    /**
     * Who a reply goes to: the author of the newest incoming message, the
     * person rather than their company. Without one (a thread that is only
     * our own mail so far) the conversation's correspondent, and without
     * that nobody, which the composer shows as an empty "To" to fill in.
     */
    replyRecipients(conversation) {
        const newest = this.newestIncoming();
        if (newest && newest.author_id) {
            return [newest.author_id];
        }
        return conversation.partner_id ? [conversation.partner_id] : [];
    }

    /** The newest message from their side in the open thread, if any. */
    newestIncoming() {
        // Newest by date, and by id when two share a second: an import
        // stamps a whole thread in one go, and the answer still has to go
        // under the last message and not the first.
        const incoming = (this.state.conversation.messages || [])
            .filter((m) => m.direction === "incoming")
            .sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : b.id - a.id));
        return incoming[0] || null;
    }

    // --------------------------------------------------------------- linking

    /** Take the suggestion the matcher made. One click, the common case. */
    async acceptSuggestion() {
        const suggestion = this.state.conversation.suggestion;
        if (suggestion) {
            await this.linkTo(suggestion.model, suggestion.res_id, "suggestion");
        }
    }

    /**
     * Open the picker: the kind of record, then the record, both searchable.
     *
     * It gets the correspondent so the second step can open on their own
     * records instead of an empty search box. `pan.mail.conversation` decides
     * what that means; this only hands over who is on the conversation.
     */
    openLinkDialog() {
        this.dialog.add(LinkDialog, {
            partnerId: this.state.selected?.partner_id || false,
            correspondent: this.state.selected?.correspondent || "",
            currentModel: this.selectedRecord?.model || "",
            onSelect: (model, resId, _label, _modelLabel, how) =>
                this.linkTo(model, resId, how === "unlink" ? "unlink" : "picker"),
        });
    }

    /**
     * Move the conversation, and say what the move bought.
     *
     * The confirmation names the conversation link rather than the move, because
     * that is the part somebody would not otherwise know happened: the rest
     * of this conversation now files itself.
     */
    async linkTo(model, resId, via = "picker") {
        const messageIds = this.state.conversation.messages.map((message) => message.id);
        if (!messageIds.length) {
            return;
        }
        // Read before the move: whether the correction stayed within one
        // kind of record is the number that decides whether step one of the
        // picker earns its click.
        const sameModel = this.selectedRecord?.model === model;
        let linked;
        try {
            linked = await this.orm.call(
                "pan.mail.routing.log", "link_to", [messageIds, model, resId]
            );
        } catch (error) {
            this.improve.failed("link", error);
            this.notification.add(_t("Could not link this conversation."), { type: "danger" });
            console.warn("[Mail Pro] linking failed", error);
            return;
        }
        this.notification.add(
            _t("Linked to %s. New mail in this conversation is linked there too.", linked.name),
            { type: "success" }
        );
        // Which way the correction came: the one-click suggestion, the
        // picker or the unlink row, and whether it stayed within one kind of
        // record. The kind itself is not sent, on purpose: a model name is a
        // fact about the customer's Odoo, not about ours; a boolean is not.
        this.improve.capture("conversation_linked", { via, same_model: sameModel });
        // The conversation is somewhere else now, so it is addressed by the
        // record it moved to. `keepSelection` then does the right thing in
        // both folders it can be linked from: in the inbox the row is still
        // there under its new record and the reader keeps their place, and in
        // an unlinked folder it is gone, so the screen moves on to the next
        // one waiting -- which is what working a queue means.
        this.state.selected = {
            ...this.state.selected, model: linked.model, res_id: linked.res_id,
        };
        // The list and the conversation at once. The conversation is re-read
        // so the chips replace the suggestion instead of the screen still
        // offering it; when the list moved on to the next row instead, its
        // own `select()` takes the pane and this read's token drops it.
        await Promise.all([
            this.refresh({ keepSelection: true }),
            this.readConversation(),
        ]);
    }

    openRecordChip(chip) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: chip.model,
            res_id: chip.res_id,
            views: [[false, "form"]],
        });
    }
}
defineProps(ConversationView);

registry.category("actions").add("pan_mail_conversation_view", ConversationView);
