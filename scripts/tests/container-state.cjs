const { writeFileSync, renameSync } = require('node:fs');
const { join } = require('node:path');
const { randomUUID } = require('node:crypto');

module.exports = function publish(root, container, write = writeFileSync) {
  // Both readers parse every entry in state/. Stage beside it on the same filesystem.
  const pending = join(root, randomUUID());
  write(pending, JSON.stringify(container));
  renameSync(pending, join(root, 'state', container.name));
};
