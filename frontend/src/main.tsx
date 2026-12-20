import React from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";
import { initTelegram } from "./lib/telegram";
import "./styles.css";

initTelegram();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
