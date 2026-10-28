# answer@v5 (flexible answering): one live check, 2026-10-28

Command: POST /api/ask on the dev container (localhost:8080), default model, 3 questions.

## What repository are we working on?

prompt answer@v5 | evidence weak | general path False | model qwen/qwen3.8-27b | cited [1, 2, 3] invalid [] | 11.3 s | warning: None

We are working on the **Ushahidi Platform** repository. 

- **What it is:** It is an open-source crisis-mapping platform built with PHP and Laravel.
- **What it does:** It allows people to send reports about crises via SMS, email, Twitter, WhatsApp, or the web. These reports are collected, moderated, categorized, and displayed on a map.
- **Where to find it:** The source code is hosted on GitHub at `https://github.com/ushahidi/platform` (SOURCE 1).

## What is OAuth?

prompt answer@v5 | evidence moderate | general path False | model qwen/qwen3.8-27b | cited [1, 2, 3] invalid [] | 5.8 s | warning: None

OAuth is a way for apps to log in to Ushahidi without sharing passwords. Think of it like a hotel key card: instead of giving the app your master key (password), you give them a temporary card (token) that only works for specific rooms (scopes).

- **Purpose**: It allows third-party apps or the Ushahidi UI to access data safely.
- **How it works**: An app asks for a token by providing its ID and secret. Ushahidi checks these and gives back a token.
- **In Ushahidi**: The system uses Laravel Passport to handle this. You can get a token for a specific user or for the system itself (client credentials).

## Where is an incoming SMS report parsed?

prompt answer@v5 | evidence moderate | general path False | model qwen/qwen3.8-27b | cited [1, 2, 3] invalid [] | 43.1 s | warning: None

Incoming SMS reports are parsed in three different places depending on which SMS provider is being used. Each location extracts the sender, message, and timestamp, then saves the report to the system.

*   **SMSSync**: `SMSSyncController::incoming` (SOURCE 1)
*   **Sislog**: `SislogController::incoming` (SOURCE 2)
*   **Infobip**: `InfobipSMSController::handleRequest` (SOURCE 3)
