// Vally loads this with `vally eval --executor-plugin ./vally-hermes-executor`.
//   hermes      runs one PersonaDesk job per trial (fresh run; Workshop 6 evals 01-20)
//   stored-run  grades one sealed Studio run from its immutable export; never runs anything
//               (evals/30-stored-run, AetherWorks Studio slice B)
import { HermesExecutor } from "./hermes-executor.js";
import { StoredRunExecutor } from "./stored-run-executor.js";

export function registerExecutors(registry) {
  registry.register(new HermesExecutor());
  registry.register(new StoredRunExecutor());
}

export { HermesExecutor, StoredRunExecutor };
