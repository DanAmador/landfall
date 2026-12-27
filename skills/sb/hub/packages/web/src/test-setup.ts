import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// findBy and waitFor give up after 1 s by default, far below testTimeout: beside the hub's full check, or after a landing
// beside a dozen Python test workers, a render takes longer (2026-12-24, 2026-12-27); 15 s, and it still returns at once
configure({ asyncUtilTimeout: 15_000 });

afterEach(cleanup);
