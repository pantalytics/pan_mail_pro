/** @odoo-module */
// The mail store keys its record models by class name on 18 and 19
// (`store.Thread`) and by model name on 20 (`store["mail.thread"]`).
export function threadModel(store) {
    return storeModel(store, "Thread", "mail.thread");
}

/** A store model by its class name (18, 19) or its model name (20). */
export function storeModel(store, className, modelName) {
    return store[className] || store[modelName];
}

/** Every record of a store model: an object up to 19, a Map on 20. */
export function storeRecords(model) {
    const records = model.records;
    return records instanceof Map ? [...records.values()] : Object.values(records);
}

/**
 * Load the named parts of a thread ("followers", "attachments") the way the
 * chatter does, the reader's read and write access included. The method is
 * `fetchData` on 18 and `fetchThreadData` from 19 on.
 */
export async function fetchThread(thread, requestList) {
    if (thread) {
        await (thread.fetchThreadData || thread.fetchData).call(thread, requestList);
    }
}
