import { useState, type JSX } from "react";
import { Header, type Screen } from "./components/Header";
import { LiveMonitor } from "./features/live/LiveMonitor";
import { Violations } from "./features/violations/Violations";
import { SystemHealth } from "./features/system/SystemHealth";
import { Voice } from "./features/voice/Voice";
import { Zones } from "./features/zones/Zones";
import { Cloud } from "./features/cloud/Cloud";
import { SimulationTools } from "./features/simulation/SimulationTools";

function App(): JSX.Element {
  const [screen, setScreen] = useState<Screen>("live");
  return (
    <div className="app-shell">
      <Header screen={screen} onScreenChange={setScreen} />
      {screen === "live" && <LiveMonitor />}
      {screen === "violations" && <Violations />}
      {screen === "system" && <SystemHealth />}
      {screen === "voice" && <Voice />}
      {screen === "zones" && <Zones />}
      {screen === "cloud" && <Cloud />}
      {screen === "simulation" && <SimulationTools />}
      <footer className="app-footer"><span>MYRISTIC / EDGE OPERATIONS CONSOLE</span><span>DEMO ENVIRONMENT · SINGLE CAMERA</span></footer>
    </div>
  );
}

export default App;
