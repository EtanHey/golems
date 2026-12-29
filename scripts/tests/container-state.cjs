const { randomUUID } = require('node:crypto');
const { renameSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');

// Both ps and stop parse every directory entry. Stage outside their scan,
// on the same filesystem, so they see either the old record or the new one.
module.exports = function publish(root, id, record, write = writeFileSync) {
  const pending = join(root, randomUUID());
  write(pending, JSON.stringify(record));
  renameSync(pending, join(root, 'state', id));
};
