import { createContext } from "react";

import type { PictureQueue, Settled } from "./loading";

export const PrintContext = createContext<{ settled: Settled; queue: PictureQueue } | null>(null);
