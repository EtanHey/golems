import { describe, expect, it } from "bun:test";
import { checkLaunchd } from "../doctor";

describe("Launchd Jobs", () => {
  const jobs = [{ name: "Fixture", label: "test.fixture" }];

  it("warns when no jobs are expected", () => {
    const result = checkLaunchd(undefined, () => ({ success: true, output: "" }));
    expect(result.status).toBe("warn");
    expect(result.message).toContain("nothing checked");
  });

  it("distinguishes a failed listing from a loaded job", () => {
    const result = checkLaunchd(jobs, () => ({ success: false, output: "test.fixture" }));
    expect(result.status).toBe("warn");
    expect(result.message).toContain("launchctl list failed");
  });

  it("checks expected jobs against a successful listing", () => {
    const result = checkLaunchd(jobs, (command) => {
      expect(command).toBe("launchctl list");
      return { success: true, output: "-\t0\ttest.fixture\n" };
    });
    expect(result.status).toBe("pass");
    expect(checkLaunchd(jobs, () => ({ success: true, output: "" })).message)
      .toContain("not loaded: Fixture");
  });
});
