# Live answers for the second repository — 2026-10-29 04:52

One batched check on the dev app (`drih-app`, http://localhost:8080): `POST /api/ask` with `repo` set, three questions on the Tasking Manager and one on Ushahidi (unchanged behaviour). Script: a four-call loop with 8 s pauses; no other LLM calls.

## `tasking_manager` — How does a mapper lock a task before working on it, and what is written to the task history?

- LLM: groq#1 `qwen/qwen3.8-27b`, prompt `answer@v5`, intent `explain`, evidence `strong`, 2.9 s
- Sources shown: backend/models/postgis/task.py:1022-1044 (tasking_manager), backend/services/mapping_service.py:88-139 (tasking_manager), backend/models/postgis/task.py:351-357 (tasking_manager), backend/models/postgis/task.py:54-64 (tasking_manager), backend/api/tasks/actions.py:42-101 (tasking_manager)
- Citations: {'cited': [1, 2, 3], 'invalid': [], 'cited_files': ['backend/models/postgis/task.py', 'backend/services/mapping_service.py'], 'uncited_sources': [], 'grounded': True}

**Simple:** When a mapper wants to work on a specific task in the HOT Tasking Manager, they must first 'lock' it. This is like putting a 'Do Not Disturb' sign on a room so no one else tries to enter while you are working.

Here is how it works:
- **Check Permissions:** The system first checks if you are allowed to map. It verifies that the project is published, you have accepted the license, and you don't already have another task locked.
- **Check Task Status:** It ensures the task is in a state where it can be mapped (not already locked by someone else or already completed).
- **Record the Action:** The system writes a record to the task's history log noting that you locked it for mapping.
- **Update the Task:** Finally, it changes the task's status to 'Locked for Mapping' and records your user ID as the person holding the lock.

This prevents two mappers from editing the same area in OpenStreetMap at the same time, which could cause data conflicts.

**Technical (first 1,500 chars):**

The process of locking a task is orchestrated by the `MappingService` class in `backend/services/mapping_service.py`. The entry point is the `lock_task_for_mapping` method, which accepts a `LockTaskDTO` containing the `task_id`, `project_id`, and `user_id` (SOURCE 2).

1. **Validation:** The service first retrieves the task. If the task is not already locked by the current user, it performs two checks:
   - `Task.is_mappable(task)`: Ensures the task is in a valid state for mapping. If not, a `MappingServiceError` is raised (SOURCE 2).
   - `ProjectService.is_user_permitted_to_map`: Checks user permissions. Specific errors are raised for cases like `USER_NOT_ACCEPTED_LICENSE`, `USER_NOT_ON_ALLOWED_LIST`, `PROJECT_NOT_PUBLISHED`, or `USER_ALREADY_HAS_TASK_LOCKED` (SOURCE 2).

2. **Execution:** If validation passes, the service calls the static method `Task.lock_task_for_mapping` in `backend/models/postgis/task.py` (SOURCE 1).

3. **History & Update:** Inside `Task.lock_task_for_mapping`:
   - It calls `Task.set_task_history` with the action `TaskAction.LOCKED_FOR_MAPPING`. This writes a record to the task history table, documenting who locked the task and when (SOURCE 1).
   - It executes a raw SQL `UPDATE` query on the `tasks` table, setting `task_status` to `TaskStatus.LOCKED_FOR_MAPPING.value` and `locked_by` to the `user_id` (SOURCE 1).

The `TaskHistory` model also defines `set_task_locked_action` to validate that the action is either `LOCKED_FOR_MAPPING` or `LOCKED_FOR_VA

## `tasking_manager` — How does a user log in with their OpenStreetMap account?

- LLM: groq#1 `qwen/qwen3.8-27b`, prompt `answer@v5`, intent `explain`, evidence `strong`, 17.7 s
- Sources shown: backend/api/system/authentication.py:23-54 (tasking_manager), backend/services/users/authentication_service.py:106-150 (tasking_manager), docs/developers/development-setup.md:13-38 (tasking_manager), backend/services/users/osm_service.py:1-9 (tasking_manager), backend/api/users/openstreetmap.py:18-61 (tasking_manager)
- Citations: {'cited': [1, 2], 'invalid': [], 'cited_files': ['backend/api/system/authentication.py', 'backend/services/users/authentication_service.py'], 'uncited_sources': [3], 'grounded': True}

**Simple:** Logging in with an OpenStreetMap (OSM) account in the Tasking Manager works like a standard 'Login with OSM' button. Here is the simple flow:

*   **Initiation:** When you click login, the Tasking Manager backend generates a secure, random 'state' token to prevent security issues and creates a link to the OSM login page.
*   **Authentication:** You are redirected to OpenStreetMap, where you enter your OSM credentials. OSM verifies your identity.
*   **Callback:** Once OSM confirms you are who you say you are, it sends your user details (like your ID and username) back to the Tasking Manager.
*   **User Setup:** The Tasking Manager checks if you are a new user. If you are new, it creates your profile in its database and sends you a welcome message. If you are returning, it updates your profile information.
*   **Session Creation:** Finally, the system generates a unique session token for you. This token acts as your 'key' to stay logged in and access the mapping tools.

**Technical (first 1,500 chars):**

The authentication flow utilizes the OAuth2 protocol with OpenStreetMap. The process begins in the API layer and concludes in the service layer:

1.  **API Endpoint (`backend/api/system/authentication.py`):** The `login` function (lines 23-54) is triggered via a GET request to `/authentication/login/`. It accepts an optional `redirect_uri` query parameter. It constructs the OSM authorization URL using `settings.OSM_SERVER_URL` and generates a random state string via `AuthenticationService.generate_random_state()`. It returns a JSON object containing the `auth_url` (for the frontend to redirect the user) and the `state` (SOURCE 1).

2.  **Service Layer (`backend/services/users/authentication_service.py`):** After the user authenticates with OSM and the callback is processed, the `AuthenticationService.login_user` method (lines 106-150) is invoked. It parses the `osm_user_details` (XML response from OSM) to extract the `osm_id`, `username` (display_name), and `user_picture` (gravatar href) (SOURCE 2).

3.  **User Persistence:** The method attempts to update an existing user via `UserService.update_user`. If a `NotFound` exception is raised, it treats the user as new, extracts the `changeset_count` from the OSM response, and registers the user via `UserService.register_user` within a database transaction. It also triggers `MessageService.send_welcome_message` for new users (SOURCE 2).

4.  **Session Generation:** Finally, `AuthenticationService.generate_session_token_for_user` c

## `tasking_manager` — What repository are we working on?

- LLM: groq#1 `qwen/qwen3.8-27b`, prompt `answer@v5`, intent `explain`, evidence `insufficient`, abstained, general knowledge, 19.7 s
- Sources shown: docs/developers/contributing-guidelines.md:37-70 (tasking_manager), docs/developers/contributing-guidelines.md:127-136 (tasking_manager), README.md:37-47 (tasking_manager), docs/sysadmins/ci-cd.md:1-30 (tasking_manager), README.md:85-91 (tasking_manager)
- Citations: {'cited': [], 'invalid': [], 'cited_files': [], 'uncited_sources': [], 'grounded': False}

**Simple:** We are working on the **HOT Tasking Manager** (Humanitarian OpenStreetMap Team's coordination tool). Specifically, the indexed repository is the Python backend of `hotosm/tasking-manager`, pinned at commit `96c0c17f488c`. This codebase includes the FastAPI REST handlers, SQLAlchemy models for PostgreSQL/PostGIS, and Pydantic DTOs. Note that the React frontend is not part of this specific index.

**Technical (first 1,500 chars):**



Warning: Answered from the model's general knowledge: nothing in the indexed code matched this question, so the answer is not verified against the repository. The closest code is listed below for reference.

## `ushahidi` — Where is an incoming SMS report parsed?

- LLM: groq#1 `qwen/qwen3.8-27b`, prompt `answer@v5`, intent `locate`, evidence `moderate`, 21.0 s
- Sources shown: src/Ushahidi/DataSource/SMSSync/SMSSyncController.php:53-95 (ushahidi), src/Ushahidi/DataSource/Sislog/SislogController.php:49-86 (ushahidi), src/Ushahidi/Addons/Infobip/InfobipSMSController.php:23-46 (ushahidi), src/Ushahidi/Addons/Mteja/ShortMessageController.php:24-49 (ushahidi), src/Ushahidi/Addons/AfricasTalking/ShortMessageController.php:23-48 (ushahidi)
- Citations: {'cited': [1, 2, 3], 'invalid': [], 'cited_files': ['src/Ushahidi/DataSource/SMSSync/SMSSyncController.php', 'src/Ushahidi/DataSource/Sislog/SislogController.php', 'src/Ushahidi/Addons/Infobip/InfobipSMSController.php'], 'uncited_sources': [], 'grounded': True}

**Simple:** Incoming SMS reports are parsed in three different places depending on which SMS provider is being used. Each location extracts the sender, message, and timestamp, then saves the data as a report.

*   **SMSSync**: Parsed in `SMSSyncController::incoming` (SOURCE 1).
*   **Sislog**: Parsed in `SislogController::incoming` (SOURCE 2).
*   **Infobip**: Parsed in `InfobipSMSController::handleRequest` (SOURCE 3).

**Technical (first 1,500 chars):**

Incoming SMS reports are parsed in the following locations:

1.  **SMSSync**: `Ushahidi\DataSource\SMSSync\SMSSyncController::incoming` (SOURCE 1). This method extracts `from`, `message`, and `sent_timestamp`, sanitizes the sender, and calls `$this->save()` with `MessageType::SMS`.
2.  **Sislog**: `Ushahidi\DataSource\Sislog\SislogController::incoming` (SOURCE 2). This method extracts `msisdn` and `msg`, sanitizes the sender, and calls `$this->save()` with `MessageType::SMS`.
3.  **Infobip**: `Ushahidi\Addons\Infobip\InfobipSMSController::handleRequest` (SOURCE 3). This method iterates over the `results` array, extracts `from`, `text`, and `receivedAt`, and calls `$this->save()` for each result with `MessageType::SMS`.
