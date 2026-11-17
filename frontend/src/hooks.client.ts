import { BrowserAgent } from '@newrelic/browser-agent/loaders/browser-agent'

// Remaining import statements

const options = {
  "info": {
    "applicationID": "601693542",
    "beacon": "bam.nr-data.net",
    "errorBeacon": "bam.nr-data.net",
    "licenseKey": "NRJS-005cb2fbb55cdc8c370",
    "sa": 1
  },
  "init": {
    "ajax": {
      "deny_list": [
        "bam.nr-data.net"
      ]
    },
    "browser_consent_mode": {
      "enabled": false
    },
    "distributed_tracing": {
      "enabled": true
    },
    "performance": {
      "capture_detail": false,
      "capture_marks": false,
      "capture_measures": true
    },
    "privacy": {
      "cookies_enabled": true
    }
  },
  "loader_config": {
    "accountID": 8743078,
    "agentID": 601693542,
    "applicationID": 601693542,
    "licenseKey": "NRJS-005cb2fbb55cdc8c370",
    "trustKey": 8743078
  }
}

// The agent loader code executes immediately on instantiation.
new BrowserAgent(options)