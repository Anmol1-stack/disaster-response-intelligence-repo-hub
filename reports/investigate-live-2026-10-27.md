# Investigate: one live run, 2026-10-27

Incident: SMS reports from Twilio are arriving with an empty message text

Mode: agents | model: None | timings: {'rules_ms': 338, 'agents_ms': 164619, 'total_ms': 164957} | AI calls: 0 | tokens: 0 prompt + 0 completion

Warning: None

Command: `curl -X POST localhost:8080/api/investigate -d '{"incident": "...", "use_ai": true}'` (dev container, CrewAI 1.15.30, Groq key chain).

Note: this run reported 0 AI calls and no model because the token counter is per thread and CrewAI calls the
model from worker threads. Fixed afterwards (the crew's LLM adapter now collects each call's usage itself;
checked offline with a fake model: 4 of 4 calls counted). The run's real token use was not recorded.

## Report

## Likely cause
The SMS message text is likely being stripped or rejected during validation before the message is persisted. The `Receive` validator checks the incoming data structure, and if the `body` field is not correctly mapped or validated, the system may save an empty string or drop the content entirely.

## Where the data enters
Data enters via `src/Ushahidi/DataSource/Twilio/TwilioController.php` at lines 27-83. The `TwilioController::handleRequest` method receives the HTTP POST from Twilio and extracts the raw SMS parameters.

## The path it takes
1. `TwilioController::handleRequest` (lines 27-83) extracts the POST data.
2. `ReceiveMessage::interact` (lines 64-109 in `src/Ushahidi/Core/Usecase/Message/ReceiveMessage.php`) orchestrates the processing.
3. `Receive::getRules` (lines 29-74 in `src/Ushahidi/Modules/V3/Validator/Message/Receive.php`) validates the payload.
4. `MessageRepository::create` (lines 188-201 in `src/Ushahidi/Modules/V3/Repository/MessageRepository.php`) persists the data.

## Tests that should catch it
Currently, there are **no tests** for `TwilioController::handleRequest` or `Receive::getRules`. Existing tests for `ReceiveMessage::interact` are located in:
- `tests/Unit/Core/Usecase/ReceiveMessageTest.php`
- `tests/Unit/DataSource/DataSourceStorageTest.php`
- `tests/spec/Core/Usecase/Message/ReceiveMessageSpec.php`

These tests may not cover the specific Twilio payload mapping or the validator's handling of the `body` field.

## Recent changes
- `Receive::getRules`: Last changed 2022-08-25 by Wisdom Ebong (1 commit).
- `TwilioController::handleRequest`: Last changed 2022-08-25 by Wisdom Ebong (4 commits).
- `ReceiveMessage::interact`: Last changed 2022-08-16 by Wisdom Ebong (2 commits).

## What to check first
1. Open `src/Ushahidi/Modules/V3/Validator/Message/Receive.php` at line 29. Inspect `getRules` to ensure the `body` field is required and correctly mapped from the Twilio POST parameter (usually `Body`).
2. Open `src/Ushahidi/DataSource/Twilio/TwilioController.php` at line 27. Verify that `handleRequest` correctly extracts the `Body` parameter from the request and passes it to the use case.
3. Run `tests/Unit/Core/Usecase/ReceiveMessageTest.php` to see if existing tests cover the message body persistence.
4. Check the git log for `src/Ushahidi/DataSource/Twilio/TwilioController.php` around 2022-08-25 to see if the parameter extraction logic was recently modified.
5. Manually POST a test SMS payload to the Twilio webhook endpoint and inspect the database entry in `MessageRepository` to confirm if

## Agent: Entry-point finder

src/Ushahidi/DataSource/Twilio/TwilioController.php:27-83 TwilioController::handleRequest: This is the primary controller action that receives the HTTP POST request from Twilio and extracts the SMS data.
src/Ushahidi/DataSource/Twilio/Twilio.php:139-143 Twilio::registerRoutes: This method defines the URL routes that map incoming Twilio webhooks to the TwilioController.
src/Ushahidi/Core/Usecase/Message/ReceiveMessage.php:64-109 ReceiveMessage::interact: This use case is invoked by the controller to process and persist the incoming message data into the system.
src/Ushahidi/Modules/V3/Validator/Message/Receive.php:29-74 Receive::getRules: This validator checks the structure and content of the incoming message data before it is processed.

## Agent: Code-path tracer

1. src/Ushahidi/DataSource/Twilio/TwilioController.php:27-83 TwilioController::handleRequest: Receives the HTTP POST request from Twilio and extracts the raw SMS data.
2. src/Ushahidi/Core/Usecase/Message/ReceiveMessage.php:64-109 ReceiveMessage::interact: Orchestrates the processing of the incoming message, preparing the entity and contact data.
3. src/Ushahidi/Modules/V3/Validator/Message/Receive.php:29-74 Receive::getRules: Validates the structure and content of the incoming message data against defined rules.
4. src/Ushahidi/Core/Usecase/Message/ReceiveMessage.php:131-144 ReceiveMessage::getContactEntity: Retrieves or creates the contact entity associated with the sender's phone number.
5. src/Ushahidi/Modules/V3/Repository/MessageRepository.php:188-201 MessageRepository::create: Persists the validated message entity into the database by converting it to an array and inserting it.

The most suspicious step is 3 (src/Ushahidi/Modules/V3/Validator/Message/Receive.php:29-74 Receive::getRules) because validation failures here are the most common cause of incident data being rejected or processed incorrectly before it reaches storage, often leading to silent drops or error states that manifest as missing incidents.

## Agent: Test and history checker

1. src/Ushahidi/Modules/V3/Validator/Message/Receive.php:29-74 (Receive::getRules)
   - Tests: None (no test file mentions the class or requests its endpoints)
   - Endpoints: None
   - Commit count: 1
   - Last change: 2022-08-25 by Wisdom Ebong
   - Risk level: Low

2. src/Ushahidi/DataSource/Twilio/TwilioController.php:27-83 (TwilioController::handleRequest)
   - Tests: None (no test file mentions the class or requests its endpoints)
   - Endpoints: None
   - Commit count: 4
   - Last change: 2022-08-25 by Wisdom Ebong
   - Risk level: Low

3. src/Ushahidi/Core/Usecase/Message/ReceiveMessage.php:64-109 (ReceiveMessage::interact)
   - Tests: tests/Unit/Core/Usecase/ReceiveMessageTest.php, tests/Unit/DataSource/DataSourceStorageTest.php, tests/spec/Core/Usecase/Message/ReceiveMessageSpec.php
   - Endpoints: None
   - Commit count: 2
   - Last change: 2022-08-16 by Wisdom Ebong
   - Risk level: Low

## Agent: Incident report writer

## Likely cause
The SMS message text is likely being stripped or rejected during validation before the message is persisted. The `Receive` validator checks the incoming data structure, and if the `body` field is not correctly mapped or validated, the system may save an empty string or drop the content entirely.

## Where the data enters
Data enters via `src/Ushahidi/DataSource/Twilio/TwilioController.php` at lines 27-83. The `TwilioController::handleRequest` method receives the HTTP POST from Twilio and extracts the raw SMS parameters.

## The path it takes
1. `TwilioController::handleRequest` (lines 27-83) extracts the POST data.
2. `ReceiveMessage::interact` (lines 64-109 in `src/Ushahidi/Core/Usecase/Message/ReceiveMessage.php`) orchestrates the processing.
3. `Receive::getRules` (lines 29-74 in `src/Ushahidi/Modules/V3/Validator/Message/Receive.php`) validates the payload.
4. `MessageRepository::create` (lines 188-201 in `src/Ushahidi/Modules/V3/Repository/MessageRepository.php`) persists the data.

## Tests that should catch it
Currently, there are **no tests** for `TwilioController::handleRequest` or `Receive::getRules`. Existing tests for `ReceiveMessage::interact` are located in:
- `tests/Unit/Core/Usecase/ReceiveMessageTest.php`
- `tests/Unit/DataSource/DataSourceStorageTest.php`
- `tests/spec/Core/Usecase/Message/ReceiveMessageSpec.php`

These tests may not cover the specific Twilio payload mapping or the validator's handling of the `body` field.

## Recent changes
- `Receive::getRules`: Last changed 2022-08-25 by Wisdom Ebong (1 commit).
- `TwilioController::handleRequest`: Last changed 2022-08-25 by Wisdom Ebong (4 commits).
- `ReceiveMessage::interact`: Last changed 2022-08-16 by Wisdom Ebong (2 commits).

## What to check first
1. Open `src/Ushahidi/Modules/V3/Validator/Message/Receive.php` at line 29. Inspect `getRules` to ensure the `body` field is required and correctly mapped from the Twilio POST parameter (usually `Body`).
2. Open `src/Ushahidi/DataSource/Twilio/TwilioController.php` at line 27. Verify that `handleRequest` correctly extracts the `Body` parameter from the request and passes it to the use case.
3. Run `tests/Unit/Core/Usecase/ReceiveMessageTest.php` to see if existing tests cover the message body persistence.
4. Check the git log for `src/Ushahidi/DataSource/Twilio/TwilioController.php` around 2022-08-25 to see if the parameter extraction logic was recently modified.
5. Manually POST a test SMS payload to the Twilio webhook endpoint and inspect the database entry in `MessageRepository` to confirm if
