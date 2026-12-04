import React from "react"
import ReactDOM from "react-dom/client"
import "@fontsource-variable/inter"
import "@fontsource-variable/source-code-pro"
import "@fontsource/stix-two-text/400.css"
import "@fontsource/stix-two-text/400-italic.css"
import "@fontsource/stix-two-text/600.css"
import { App } from "./App"
import "./styles.css"

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
)
