import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";
import { Opening } from "./ui";
import { registerServiceWorker } from "./web";

registerServiceWorker();
createRoot(document.getElementById("root")!).render(<StrictMode><Opening /><App /></StrictMode>);
