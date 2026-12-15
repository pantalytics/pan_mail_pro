/** @odoo-module */
/**
 * A host name as a person reads it (#9, improve3): the Internal Domains list
 * stores `xn--bcher-kva.de`, the form every mail header carries
 * (`pan_mail_domain.ascii_host`), and shows `bücher.de`. Only the display:
 * what is typed is stored the way the model makes it.
 */

import { registry } from "@web/core/registry";
import { CharField, charField } from "@web/views/fields/char/char_field";

// RFC 3492, the decoding half: the parameters of the IDNA profile.
const BASE = 36;
const TMIN = 1;
const TMAX = 26;
const SKEW = 38;
const DAMP = 700;

function adapt(delta, points, first) {
    let k = 0;
    delta = first ? Math.floor(delta / DAMP) : delta >> 1;
    delta += Math.floor(delta / points);
    while (delta > ((BASE - TMIN) * TMAX) >> 1) {
        delta = Math.floor(delta / (BASE - TMIN));
        k += BASE;
    }
    return k + Math.floor(((BASE - TMIN + 1) * delta) / (delta + SKEW));
}

function digit(code) {
    if (code >= 0x30 && code < 0x3a) {
        return code - 0x30 + 26;
    }
    if (code >= 0x41 && code < 0x5b) {
        return code - 0x41;
    }
    if (code >= 0x61 && code < 0x7b) {
        return code - 0x61;
    }
    return BASE;
}

function decodeLabel(input) {
    const output = [];
    const basic = Math.max(input.lastIndexOf("-"), 0);
    for (let j = 0; j < basic; j++) {
        output.push(input.charCodeAt(j));
    }
    let n = 128;
    let bias = 72;
    let i = 0;
    for (let index = basic > 0 ? basic + 1 : 0; index < input.length; ) {
        const old = i;
        let w = 1;
        for (let k = BASE; ; k += BASE) {
            if (index >= input.length) {
                throw new Error("truncated");
            }
            const d = digit(input.charCodeAt(index++));
            if (d >= BASE) {
                throw new Error("not a digit");
            }
            i += d * w;
            const t = k <= bias ? TMIN : k >= bias + TMAX ? TMAX : k - bias;
            if (d < t) {
                break;
            }
            w *= BASE - t;
        }
        const length = output.length + 1;
        bias = adapt(i - old, length, old === 0);
        n += Math.floor(i / length);
        i %= length;
        output.splice(i++, 0, n);
    }
    return String.fromCodePoint(...output);
}

/** Is `decoded` what an `xn--` label can stand for? Not empty, not plain
 * ASCII (that would have been written as is), no dot or control character. */
function plausibleLabel(decoded) {
    return Boolean(decoded) && /[^\x00-\x7f]/.test(decoded)
        && !/[\x00-\x20.\x7f-\x9f]/.test(decoded);
}

/** `xn--bcher-kva.de` as `bücher.de`; a label that does not decode, or
 * decodes to nothing a host could be, stays as stored (`xn--.de` is not `.de`). */
export function unicodeHost(host) {
    return (host || "")
        .split(".")
        .map((label) => {
            if (!label.toLowerCase().startsWith("xn--")) {
                return label;
            }
            try {
                const decoded = decodeLabel(label.slice(4));
                return plausibleLabel(decoded) ? decoded : label;
            } catch {
                return label;
            }
        })
        .join(".");
}

export class HostField extends CharField {
    get formattedValue() {
        return unicodeHost(super.formattedValue);
    }
}

registry.category("fields").add("mailpro_host", { ...charField, component: HostField });
