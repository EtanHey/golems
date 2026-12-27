import type { CoachProtocol } from "../protocol";

export function makeProtocol(): CoachProtocol {
  return {
    sleep: {
      phase: "shift",
      currentDay: 7,
      targetBed: "02:30",
      targetWake: "10:30",
      hardCodingStop: "00:30",
      preSleepBufferMinutes: 120,
      windDownDuration: 120,
      baselines: {
        avgHRV: null,
        avgRHR: null,
        sleepNeed: 8,
        recoveryGreenThreshold: 67,
        recoveryYellowThreshold: 34,
      },
    },
    body: {
      injuries: [
        {
          area: "right knee",
          type: "strain",
          avoidMovements: ["high-impact jumping"],
          painThreshold: 3,
        },
      ],
      workoutTiming: "after-wake",
      workoutTypes: ["easy-run", "zone2", "bodyweight", "walk", "stretching"],
    },
    career: {
      phase: "active-search",
      interviewPrepRotation: {
        Sunday: "System Design",
        Monday: "Leetcode",
        Tuesday: "Code Review",
        Wednesday: "Optimization",
        Thursday: "Behavioral-Technical",
      },
      dailyApplicationTarget: 2,
      strategy: "quality-targeted",
    },
    schedule: {
      flowBlocks: 3,
      flowBlockMinutes: 90,
      breakMinutes: 15,
      shabbatAware: true,
    },
    huberman: {
      morningLight: { minMinutes: 5, cloudyMinutes: 20, withinMinutesOfWake: 60 },
      caffeineDelay: { minutesAfterWake: 120 },
      ultradianCycle: { focusMinutes: 90, breakMinutes: 15 },
      nsdr: { durationMinutes: 10, idealTime: "14:00" },
      afternoonLight: { minMinutes: 10, idealTime: "15:00" },
      preSleepNoFood: { hoursBeforeBed: 3 },
      preSleepNoScreens: { hoursBeforeBed: 2 },
      lastCaffeine: { hoursBeforeBed: 10 },
      roomTemp: { celsius: { min: 18, max: 20 } },
      supplements: {
        preSleep: [
          { name: "Magnesium L-Threonate", dose: "145mg", minutesBeforeBed: 60 },
          { name: "Apigenin", dose: "50mg", minutesBeforeBed: 60 },
        ],
      },
    },
    coaching: { tone: "direct-casual", language: "english", neverNag: true },
  };
}
