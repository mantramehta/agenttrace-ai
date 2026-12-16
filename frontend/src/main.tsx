import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { AppRoutes } from "./App";
import { HealthProvider } from "./api/health";
import "./index.css";

const root = document.getElementById("root");
if (root === null) throw new Error("index.html has no #root element");

createRoot(root).render(
  <StrictMode>
    <BrowserRouter>
      <HealthProvider>
        <AppRoutes />
      </HealthProvider>
    </BrowserRouter>
  </StrictMode>,
);
