#!/usr/bin/env bun
/**
 * Pipeline Intelligence CLI
 *
 * Usage:
 *   bun run pipeline route "Create a BrainLayer store counts infographic"
 *   bun run pipeline route "Animated code demo of the new API" --execute
 *   bun run pipeline list
 */

import { getRegistry, routeIdea, executePlan } from "../src/pipeline";
import type { OutputFormat } from "../src/pipeline";

const extensions = new Map<string, OutputFormat>([
  ["image/png", "png"], ["image/jpeg", "jpg"], ["image/webp", "webp"],
  ["image/svg+xml", "svg"], ["image/gif", "gif"], ["video/mp4", "mp4"],
  ["application/pdf", "pdf"],
]);

const args = process.argv.slice(2);
const command = args[0];

if (!command || command === "--help") {
  console.log(`
Pipeline Intelligence CLI

Commands:
  route <idea> [--format png|mp4|...] [--project name] [--execute]
    Route an idea to the best pipeline. Add --execute to also run it.

  list
    List all available pipelines.

Examples:
  bun run pipeline route "BrainLayer store counts chart"
  bun run pipeline route "Animated code demo" --execute
  bun run pipeline route "Generate a meme about TypeScript" --format png
`);
  process.exit(0);
}

async function main() {
  switch (command) {
    case "route": {
      const idea = args[1];
      if (!idea) {
        console.error("Error: idea is required. Usage: bun run pipeline route \"your idea\"");
        process.exit(1);
      }

      const format = args.includes("--format")
        ? args[args.indexOf("--format") + 1] as OutputFormat
        : undefined;
      const project = args.includes("--project")
        ? args[args.indexOf("--project") + 1]
        : undefined;
      const shouldExecute = args.includes("--execute");

      console.log(`Routing: "${idea}"`);
      if (format) console.log(`  Preferred format: ${format}`);
      if (project) console.log(`  Project: ${project}`);
      console.log();

      const result = await routeIdea({
        idea,
        preferredFormat: format,
        project,
      });

      if (!result.success || !result.steps.length) {
        console.error(`Routing failed: ${result.reasoning || "No pipeline selected. Try a different idea."}`);
        process.exit(1);
      }

      console.log(`Confidence: ${(result.confidence * 100).toFixed(0)}%`);
      console.log(`Multi-pipeline: ${result.isMultiPipeline ? "yes" : "no"}`);
      console.log(`Reasoning: ${result.reasoning}`);
      console.log();

      for (const step of result.steps) {
        console.log(`  Pipeline: ${step.pipelineId}`);
        console.log(`  Reason: ${step.reason}`);
        console.log(`  Output: ${step.outputFormat}`);
        if (Object.keys(step.params).length > 0) {
          console.log(`  Params: ${JSON.stringify(step.params)}`);
        }
        console.log();
      }

      if (shouldExecute) {
        console.log("Executing pipeline...");
        const execResult = await executePlan(result, {
          project,
        });

        if (execResult.success) {
          for (const output of execResult.outputs) {
            if (output.outputPath?.trim()) continue;
            if (!output.outputBase64?.trim()) {
              console.error(`Execution failed: ${output.pipelineId} returned no file or data`);
              process.exit(1);
            }
            const extension = extensions.get(output.mimeType.split(";")[0].trim().toLowerCase());
            if (!extension) {
              console.error(`Execution failed: unsupported MIME type ${output.mimeType}`);
              process.exit(1);
            }
            output.outputPath = `out/${output.pipelineId}-${crypto.randomUUID()}.${extension}`;
            await Bun.write(output.outputPath, Buffer.from(output.outputBase64, "base64"));
          }
          console.log(`Done in ${execResult.totalDurationMs}ms`);
          for (const output of execResult.outputs) {
            console.log(`  ${output.pipelineId}: ${output.outputPath?.trim()} [${output.mimeType}]`);
          }
        } else {
          console.error(`Execution failed: ${execResult.error}`);
          process.exit(1);
        }
      }
      break;
    }

    case "list": {
      const registry = getRegistry();
      console.log("Available Pipelines\n");
      for (const p of registry.pipelines) {
        console.log(`  ${p.id} — ${p.name}`);
        console.log(`    ${p.description}`);
        console.log(`    Inputs: ${p.inputs.join(", ")}`);
        console.log(`    Outputs: ${p.outputs.join(", ")}`);
        console.log(`    Speed: ${p.speed}/10  Quality: ${p.quality}/10  Cost: ${p.cost}/10`);
        console.log(`    Best for: ${p.bestFor.join(", ")}`);
        console.log();
      }
      break;
    }

    default:
      console.error(`Unknown command: ${command}. Use --help for usage.`);
      process.exit(1);
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
