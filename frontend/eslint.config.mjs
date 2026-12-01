import nextVitals from 'eslint-config-next/core-web-vitals';

export default [
  ...nextVitals,
  // Keep existing diagnostics visible and enforce the upstream severity in other files.
  {
    files: ["src/app/(dashboard)/deliverables/page.tsx"],
    rules: { "react-hooks/immutability": "warn" },
  },
  {
    files: ["src/components/journal/CaptureDialog.tsx"],
    rules: { "react-hooks/purity": "warn" },
  },
  {
    files: [
      "src/app/(dashboard)/tracker/page.tsx",
      "src/components/ui/Modal.tsx",
      "src/lib/useTimeTrackerChanges.ts",
    ],
    rules: { "react-hooks/refs": "warn" },
  },
  {
    files: [
      "src/app/(auth)/login/page.tsx",
      "src/app/(auth)/register/page.tsx",
      "src/app/(dashboard)/conversation/page.tsx",
      "src/app/(dashboard)/goals/page.tsx",
      "src/app/(dashboard)/knowledge/page.tsx",
      "src/app/(dashboard)/tracker/page.tsx",
      "src/components/Timer.tsx",
      "src/components/journal/Daybook.tsx",
      "src/components/journal/QuarterDeliverables.tsx",
      "src/components/journal/RewardShelf.tsx",
      "src/components/layout/DashboardLayout.tsx",
      "src/hooks/useGoals.ts",
      "src/hooks/useTimelogs.ts",
      "src/hooks/useVisions.ts",
    ],
    rules: { "react-hooks/set-state-in-effect": "warn" },
  },
];
