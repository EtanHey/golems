import { registerFixtureCleanup } from "./rollup-test-parts/common.mjs";
registerFixtureCleanup();
// Test entry point; each import registers its original cases.
import "./rollup-test-parts/cases01.mjs";
import "./rollup-test-parts/cases02.mjs";
