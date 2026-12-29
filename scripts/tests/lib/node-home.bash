# Resolve once per setup, before the child switches HOME.
fixture_node() {
    node -p 'process.execPath'
}
