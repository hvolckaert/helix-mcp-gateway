package com.example.helix.bridge;

import com.bmc.arsys.api.ARException;
import com.bmc.arsys.api.ARServerUser;
import com.bmc.arsys.api.ARErrors;
import com.bmc.arsys.api.CharacterFieldLimit;
import com.bmc.arsys.api.Constants;
import com.bmc.arsys.api.CoordinateInfo;
import com.bmc.arsys.api.View;
import com.bmc.arsys.api.ViewCriteria;
import com.bmc.arsys.api.DataType;
import com.bmc.arsys.api.DateInfo;
import com.bmc.arsys.api.Entry;
import com.bmc.arsys.api.EnumItem;
import com.bmc.arsys.api.Field;
import com.bmc.arsys.api.FieldCriteria;
import com.bmc.arsys.api.Menu;
import com.bmc.arsys.api.MenuCriteria;
import com.bmc.arsys.api.MenuItem;
import com.bmc.arsys.api.OutputInteger;
import com.bmc.arsys.api.PermissionInfo;
import com.bmc.arsys.api.QualifierInfo;
import com.bmc.arsys.api.ServerInfoMap;
import com.bmc.arsys.api.SelectionFieldLimit;
import com.bmc.arsys.api.SortInfo;
import com.bmc.arsys.api.SQLResult;
import com.bmc.arsys.api.StatusInfo;
import com.bmc.arsys.api.Time;
import com.bmc.arsys.api.Timestamp;
import com.bmc.arsys.api.Value;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Executors;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

public final class ArapiBridge {
    private static final int DEFAULT_PORT = 8090;
    private static final int DEFAULT_THREADS = 4;
    private static final int MAX_BODY_BYTES = 65_536;
    private static final int MAX_RESPONSE_BYTES = 8 * 1024 * 1024;
    private static final int MAX_FORMS = 100_000;
    private static final int MAX_FIELDS = 100_000;
    private static final int MAX_VIEWS = 4096;
    private static final Map<Integer, String> DISPLAY_PROPERTY_NAMES = displayPropertyNames();
    private static final int MAX_SELECTION_VALUES = 4_096;
    private static final int MAX_MENU_VALUES = 500;
    private static final int MAX_MENU_DEPTH = 32;
    private static final int MAX_MENU_VALUE_LENGTH = 8_192;
    private static final int MAX_SELECTED_FIELDS = 128;
    private static final int MAX_WRITE_FIELDS = 32;
    private static final int MAX_SORT_FIELDS = 8;
    private static final int MAX_ENTRIES = 100_000;
    private static final int MAX_OFFSET = 10_000_000;
    private static final int MAX_NAME_LENGTH = 255;
    private static final int MAX_QUALIFICATION_LENGTH = 8_192;
    private static final int MAX_SQL_LENGTH = 32_768;
    private static final int MAX_WRITE_VALUE_LENGTH = 8_192;
    private static final long MAX_TIMESTAMP = 253_402_300_799L;
    private static final int UPDATE_LOCK_STRIPES = 64;
    private static final Object[] UPDATE_LOCKS = createUpdateLocks();
    private static final String BRIDGE_TOKEN = System.getenv(
        "HELIX_ARAPI_BRIDGE_TOKEN"
    );

    private ArapiBridge() {
    }

    public static void main(String[] args) throws IOException {
        String host = readLoopbackHost("HELIX_ARAPI_BRIDGE_HOST");
        int port = readBoundedInteger(
            "HELIX_ARAPI_BRIDGE_PORT",
            DEFAULT_PORT,
            1,
            65_535
        );
        int threads = readBoundedInteger(
            "HELIX_ARAPI_BRIDGE_THREADS",
            DEFAULT_THREADS,
            1,
            32
        );
        HttpServer server = HttpServer.create(
            new InetSocketAddress(host, port),
            0
        );
        server.createContext("/health", new HealthHandler());
        server.createContext(
            "/v1/authentication/probe",
            new AuthenticationProbeHandler()
        );
        server.createContext("/v1/forms", new FormsHandler());
        server.createContext("/v1/fields", new FieldsHandler());
        server.createContext("/v1/fields/definition", new FieldDefinitionHandler());
        server.createContext("/v1/views", new ViewsHandler());
        server.createContext("/v1/views/definition", new ViewDefinitionHandler());
        server.createContext(
            "/v1/fields/selection-values",
            new FieldSelectionValuesHandler()
        );
        server.createContext(
            "/v1/fields/menu-metadata",
            new FieldMenuMetadataHandler()
        );
        server.createContext(
            "/v1/fields/menu-values",
            new FieldMenuValuesHandler()
        );
        server.createContext("/v1/entries/query", new QueryEntriesHandler());
        server.createContext("/v1/entries/get", new GetEntryHandler());
        server.createContext(
            "/v1/entries/prepare-update",
            new PrepareUpdateHandler()
        );
        server.createContext("/v1/entries/create", new CreateEntryHandler());
        server.createContext("/v1/cmdb/reserve", new CmdbHandler("reserve"));
        server.createContext("/v1/cmdb/create", new CmdbHandler("create"));
        server.createContext("/v1/cmdb/get", new CmdbHandler("get"));
        server.createContext("/v1/entries/update-checked", new UpdateEntryHandler());
        server.createContext("/v1/entries/verify", new VerifyEntryHandler());
        server.createContext("/v1/sql/query", new SqlQueryHandler());
        server.setExecutor(Executors.newFixedThreadPool(threads));
        server.start();
        System.err.println(
            "Helix ARAPI bridge listening on " + host + ":" + port
        );
    }

    private static String readLoopbackHost(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) {
            return "127.0.0.1";
        }
        if (
            !"127.0.0.1".equals(value)
            && !"::1".equals(value)
            && !"localhost".equals(value)
        ) {
            throw new IllegalArgumentException(name + " must be loopback");
        }
        return value;
    }

    private static int readBoundedInteger(
        String name,
        int defaultValue,
        int minimum,
        int maximum
    ) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) {
            return defaultValue;
        }
        try {
            int parsed = Integer.parseInt(value);
            if (parsed < minimum || parsed > maximum) {
                throw new IllegalArgumentException(name + " is out of range");
            }
            return parsed;
        } catch (NumberFormatException error) {
            throw new IllegalArgumentException(name + " is invalid");
        }
    }

    private static final class HealthHandler implements HttpHandler {
        @Override
        public void handle(HttpExchange exchange) throws IOException {
            if (
                !"/health".equals(exchange.getRequestURI().getPath())
                || !"GET".equals(exchange.getRequestMethod())
            ) {
                respond(exchange, 405, "{\"error\":\"method not allowed\"}");
                return;
            }
            if (BRIDGE_TOKEN != null && !BRIDGE_TOKEN.isBlank()) {
                String challenge = exchange.getRequestHeaders().getFirst(
                    "X-Helix-Bridge-Challenge"
                );
                if (challenge == null || challenge.length() > 256) {
                    respond(exchange, 403, "{\"error\":\"forbidden\"}");
                    return;
                }
                exchange.getResponseHeaders().set(
                    "X-Helix-Bridge-Proof",
                    bridgeProof(challenge)
                );
            }
            exchange.getResponseHeaders().set(
                "X-Helix-CMDB-Support", CmdbProvider.SDK == null ? "inactive" : "active"
            );
            respond(exchange, 200, "{\"status\":\"ok\"}");
        }
    }

    private static final class AuthenticationProbeHandler
        extends ArapiHandler {
        AuthenticationProbeHandler() {
            super("/v1/authentication/probe");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) {
            return "{\"status\":\"authenticated\"}";
        }
    }

    private abstract static class ArapiHandler implements HttpHandler {
        private final String path;

        ArapiHandler(String path) {
            this.path = path;
        }

        @Override
        public final void handle(HttpExchange exchange) throws IOException {
            if (
                !path.equals(exchange.getRequestURI().getPath())
                || !"POST".equals(exchange.getRequestMethod())
            ) {
                respond(exchange, 405, "{\"error\":\"method not allowed\"}");
                return;
            }
            if (!authorizedBridgeRequest(exchange)) {
                respond(exchange, 403, "{\"error\":\"forbidden\"}");
                return;
            }
            try {
                Map<String, String> input = readFormBody(exchange);
                String payload = withUser(input, user -> execute(user, input));
                respond(exchange, 200, payload);
            } catch (AmbiguousField error) {
                respond(
                    exchange,
                    400,
                    "{\"error\":\"ambiguous field name\","
                        + "\"code\":\"FORM_FIELD_AMBIGUOUS\"}"
                );
            } catch (BadRequest error) {
                respond(exchange, 400, "{\"error\":\"invalid request\"}");
            } catch (Conflict error) {
                respond(
                    exchange,
                    409,
                    "{\"error\":\"entry changed after it was read\"}"
                );
            } catch (AdminRequired error) {
                respond(
                    exchange,
                    403,
                    "{\"error\":\"ARAPI administrator permission required\","
                        + "\"code\":\"ARAPI_ADMIN_REQUIRED\"}"
                );
            } catch (ARException error) {
                if (hasArapiError(error, ARErrors.AR_ERROR_MUST_BE_ADMIN)) {
                    respond(
                        exchange,
                        403,
                        "{\"error\":\"ARAPI administrator permission required\","
                            + "\"code\":\"ARAPI_ADMIN_REQUIRED\"}"
                    );
                    return;
                }
                int status = hasArapiError(
                    error,
                    ARErrors.AR_ERROR_MODIFIED_SINCE_GET
                ) ? 409 : 502;
                respond(exchange, status, encodeArapiError(error));
            } catch (RuntimeException error) {
                respond(exchange, 500, "{\"error\":\"bridge operation failed\"}");
            }
        }

        protected abstract String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest, AdminRequired;
    }

    private static final class SqlQueryHandler extends ArapiHandler {
        SqlQueryHandler() {
            super("/v1/sql/query");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest, AdminRequired {
            String sql = requiredSql(input, "sql", MAX_SQL_LENGTH);
            if (!isReadOnlySql(sql)) {
                throw new BadRequest();
            }
            int limit = boundedInteger(input, "limit", 1, MAX_ENTRIES);
            int columnCount = boundedInteger(
                input,
                "column_count",
                1,
                MAX_SELECTED_FIELDS
            );
            if (!user.isAdministrator()) {
                throw new AdminRequired();
            }
            SQLResult result = user.getListSQL(sql, limit + 1, false);
            List<List<Value>> rows = result == null
                ? List.of()
                : result.getContents();
            if (rows == null) {
                rows = List.of();
            }
            if (rows.size() > limit + 1) {
                throw new IllegalStateException(
                    "ARAPI returned too many SQL rows"
                );
            }
            return encodeSqlRows(rows, limit, columnCount);
        }
    }

    private static final class FormsHandler extends ArapiHandler {
        FormsHandler() {
            super("/v1/forms");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException {
            List<String> forms = new ArrayList<>(user.getListForm());
            if (forms.size() > MAX_FORMS) {
                throw new IllegalStateException("form catalog is too large");
            }
            forms.sort(String.CASE_INSENSITIVE_ORDER);
            return encodeForms(forms);
        }
    }

    private static final class FieldsHandler extends ArapiHandler {
        FieldsHandler() {
            super("/v1/fields");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            List<Field> fields = loadFields(user, form);
            return encodeFields(fields);
        }
    }

    private static final class ViewsHandler extends ArapiHandler {
        ViewsHandler() { super("/v1/views"); }

        @Override
        protected String execute(ARServerUser user, Map<String, String> input)
            throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            ViewCriteria criteria = new ViewCriteria();
            criteria.setPropertiesToRetrieve(ViewCriteria.VIEW_NAME | ViewCriteria.LOCALE | ViewCriteria.VUI_TYPE);
            List<View> views = user.getListViewObjects(form, 0L, criteria);
            if (views == null || views.size() > MAX_VIEWS) {
                throw new IllegalStateException("invalid view catalog");
            }
            views = new ArrayList<>(views);
            views.sort(Comparator.comparingInt(View::getVUIId));
            StringBuilder out = new StringBuilder("{\"views\":[");
            Set<Integer> ids = new HashSet<>();
            for (View view : views) {
                if (!ids.add(view.getVUIId())) throw new IllegalStateException("duplicate view ID");
                if (ids.size() > 1) out.append(',');
                appendViewIdentity(out, view);
                out.append('}');
            }
            return out.append("]}").toString();
        }
    }

    private static final class ViewDefinitionHandler extends ArapiHandler {
        ViewDefinitionHandler() { super("/v1/views/definition"); }

        @Override
        protected String execute(ARServerUser user, Map<String, String> input)
            throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            int viewId = boundedInteger(input, "view_id", 1, Integer.MAX_VALUE);
            String requested = input.get("field_ids");
            if (requested == null) throw new BadRequest();
            List<String> parts = requested.isEmpty() ? List.of() : splitList(requested, MAX_SELECTED_FIELDS);
            int[] ids = new int[parts.size()];
            Set<Integer> expected = new HashSet<>();
            for (int i = 0; i < parts.size(); i++) {
                ids[i] = boundedInteger(Map.of("id", parts.get(i)), "id", 1, Integer.MAX_VALUE);
                if (!expected.add(ids[i])) throw new BadRequest();
            }
            View view = user.getView(form, viewId);
            if (view == null || view.getVUIId() != viewId || !form.equals(view.getFormName())) {
                throw new IllegalStateException("view identity mismatch");
            }
            FieldCriteria criteria = new FieldCriteria();
            criteria.setPropertiesToRetrieve(FieldCriteria.FIELD_NAME | FieldCriteria.DATATYPE | FieldCriteria.DISPLAY_INSTANCE_LIST);
            List<Field> fields = ids.length == 0 ? List.of() : user.getListFieldObjects(form, ids, criteria);
            if (fields == null || fields.size() != ids.length) throw new IllegalStateException("field identity mismatch");
            Set<Integer> actual = new HashSet<>();
            for (Field field : fields) {
                if (!actual.add(field.getFieldID())) throw new IllegalStateException("duplicate field ID");
            }
            if (!actual.equals(expected)) throw new IllegalStateException("field identity mismatch");
            return encodeViewDefinition(view, fields);
        }
    }

    private static final class FieldDefinitionHandler extends ArapiHandler {
        FieldDefinitionHandler() {
            super("/v1/fields/definition");
        }

        @Override
        protected String execute(ARServerUser user, Map<String, String> input)
            throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            int id = boundedInteger(input, "field_id", 1, Integer.MAX_VALUE);
            FieldCriteria criteria = new FieldCriteria();
            criteria.setPropertiesToRetrieve(
                FieldCriteria.FIELD_NAME | FieldCriteria.DATATYPE
                    | FieldCriteria.LIMIT | FieldCriteria.DEFAULT_VALUE
                    | FieldCriteria.OPTION | FieldCriteria.CREATE_MODE
                    | FieldCriteria.SETFIELD_OPTION | FieldCriteria.AUDIT_OPTION
                    | FieldCriteria.PERMISSIONS
            );
            return encodeFieldDefinition(user.getField(form, id, criteria));
        }
    }

    private static final class FieldSelectionValuesHandler
        extends ArapiHandler {
        FieldSelectionValuesHandler() {
            super("/v1/fields/selection-values");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            int fieldId = boundedInteger(
                input,
                "field_id",
                1,
                Integer.MAX_VALUE
            );
            FieldCriteria criteria = new FieldCriteria();
            criteria.setPropertiesToRetrieve(
                FieldCriteria.FIELD_NAME
                    | FieldCriteria.DATATYPE
                    | FieldCriteria.LIMIT
            );
            Field field = user.getField(form, fieldId, criteria);
            return encodeFieldSelectionValues(field);
        }
    }

    private static final class FieldMenuMetadataHandler extends ArapiHandler {
        FieldMenuMetadataHandler() {
            super("/v1/fields/menu-metadata");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            int fieldId = boundedInteger(
                input,
                "field_id",
                1,
                Integer.MAX_VALUE
            );
            FieldCriteria criteria = new FieldCriteria();
            criteria.setPropertiesToRetrieve(
                FieldCriteria.FIELD_NAME
                    | FieldCriteria.DATATYPE
                    | FieldCriteria.LIMIT
            );
            Field field = user.getField(form, fieldId, criteria);
            return encodeFieldMenuMetadata(field);
        }
    }

    private static final class FieldMenuValuesHandler extends ArapiHandler {
        FieldMenuValuesHandler() {
            super("/v1/fields/menu-values");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            int fieldId = boundedInteger(
                input,
                "field_id",
                1,
                Integer.MAX_VALUE
            );
            int limit = boundedInteger(
                input,
                "limit",
                1,
                MAX_MENU_VALUES
            );
            FieldCriteria fieldCriteria = new FieldCriteria();
            fieldCriteria.setPropertiesToRetrieve(
                FieldCriteria.FIELD_NAME
                    | FieldCriteria.DATATYPE
                    | FieldCriteria.LIMIT
            );
            Field field = user.getField(form, fieldId, fieldCriteria);
            CharacterFieldLimit fieldLimit = characterFieldLimit(field);
            if (fieldLimit == null || !hasCharacterMenu(fieldLimit)) {
                return encodeFieldMenuValuesWithoutMenu(field, limit);
            }
            String menuName = fieldLimit.getCharMenu().strip();
            MenuCriteria menuCriteria = new MenuCriteria();
            menuCriteria.setPropertiesToRetrieve(
                MenuCriteria.MENU_DEFINITION
            );
            Menu menu = user.getMenu(menuName, menuCriteria);
            if (menu == null) {
                throw new IllegalStateException("ARAPI returned no menu");
            }
            List<MenuItem> expanded = user.expandMenu(
                menu,
                new Entry(),
                new Entry(),
                limit + 1,
                null
            );
            return encodeFieldMenuValues(
                field,
                fieldLimit,
                menu,
                expanded,
                limit
            );
        }
    }

    private static final class QueryEntriesHandler extends ArapiHandler {
        QueryEntriesHandler() {
            super("/v1/entries/query");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            List<Field> fields = loadFields(user, form);
            FieldSelection selected = selectFields(
                fields,
                requiredText(input, "fields", MAX_BODY_BYTES),
                MAX_SELECTED_FIELDS
            );
            int offset = boundedInteger(input, "offset", 0, MAX_OFFSET);
            int limit = boundedInteger(input, "limit", 1, MAX_ENTRIES);
            boolean includeTotal = parseBoolean(
                input.getOrDefault("include_total", "false")
            );
            String qualificationText = optionalText(
                input,
                "qualification",
                MAX_QUALIFICATION_LENGTH
            );
            QualifierInfo qualification = qualificationText.isBlank()
                ? matchAllQualification(user, form, fields)
                : user.parseQualification(form, qualificationText);
            List<SortInfo> sort = parseSort(
                input.getOrDefault("sort", ""),
                fields
            );
            OutputInteger total = new OutputInteger();
            List<Entry> entries = user.getListEntryObjects(
                form,
                qualification,
                offset,
                limit,
                sort,
                selected.ids,
                false,
                total
            );
            if (entries.size() > limit) {
                throw new IllegalStateException(
                    "ARAPI returned too many entries"
                );
            }
            return encodeEntries(
                entries,
                selected,
                offset,
                limit,
                includeTotal ? total.longValue() : null
            );
        }
    }

    private static final class GetEntryHandler extends ArapiHandler {
        GetEntryHandler() {
            super("/v1/entries/get");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            String entryId = requiredText(
                input,
                "entry_id",
                MAX_NAME_LENGTH
            );
            List<Field> fields = loadFields(user, form);
            FieldSelection selected = selectFields(
                fields,
                requiredText(input, "fields", MAX_BODY_BYTES),
                MAX_SELECTED_FIELDS
            );
            Entry entry = user.getEntry(form, entryId, selected.ids);
            return encodeEntryResult(entryId, entry, selected);
        }
    }

    private static final class PrepareUpdateHandler extends ArapiHandler {
        PrepareUpdateHandler() {
            super("/v1/entries/prepare-update");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            String entryId = requiredText(
                input,
                "entry_id",
                MAX_NAME_LENGTH
            );
            List<Field> fields = loadFields(user, form);
            FieldSelection selected = selectFields(
                fields,
                requiredText(input, "fields", MAX_BODY_BYTES),
                MAX_WRITE_FIELDS
            );
            Entry entry = user.getEntry(
                form,
                entryId,
                includeModifiedDate(selected.ids)
            );
            long precondition = readModifiedDate(entry);
            boolean clear = "1".equals(input.get("clear"));
            if (clear) {
                if (selected.ids.length != 1) throw new BadRequest();
                checkClearField(fields, selected.ids[0]);
            }
            return encodePreparedEntry(
                entryId,
                entry,
                selected,
                precondition,
                WriteValueSnapshot.fingerprint(entry, fields, selected.ids), clear
            );
        }
    }

    public interface CmdbOperations {
        String reserve(ARServerUser user) throws ARException;
        Map<String,Object> get(ARServerUser user, String form, String dataset, String id,
            List<String> fields) throws ARException;
        String create(ARServerUser user, String form, Map<String, Value> attributes)
            throws ARException;
    }

    private static final class CmdbProvider {
        static final CmdbOperations SDK = load();

        private static CmdbOperations load() {
            try {
                return Class.forName("com.example.helix.bridge.CmdbSdk")
                    .asSubclass(CmdbOperations.class).getConstructor().newInstance();
            } catch (ReflectiveOperationException | LinkageError unavailable) {
                return null;
            }
        }
    }

    private static final class CmdbHandler extends ArapiHandler {
        private final String operation;

        CmdbHandler(String operation) {
            super("/v1/cmdb/" + operation);
            this.operation = operation;
        }

        @Override
        protected String execute(ARServerUser user, Map<String, String> input)
            throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            if (!Set.of("BMC.CORE:BMC_ComputerSystem", "BMC.CORE:BMC_Dependency").contains(form)) {
                throw new BadRequest();
            }
            CmdbOperations sdk = CmdbProvider.SDK;
            if (sdk == null) {
                throw new BadRequest();
            }
            String value;
            String key;
            if (operation.equals("get")) {
                List<String> fields = splitList(requiredText(input, "fields", MAX_BODY_BYTES), 32);
                String id = requiredText(input, "instance_id", MAX_NAME_LENGTH);
                String dataset = requiredText(input, "dataset_id", MAX_NAME_LENGTH);
                Map<String,Object> attributes = sdk.get(user, form, dataset, id, fields);
                StringBuilder output = new StringBuilder("{");
                for (String field : fields) {
                    if (output.length() > 1) output.append(',');
                    appendJsonString(output, field);
                    output.append(':');
                    appendJsonValue(output, attributes.get(field));
                }
                return output.append('}').toString();
            }
            if (operation.equals("reserve")) {
                value = sdk.reserve(user);
                key = "instance_id";
            } else {
                List<Field> fields = loadFields(user, form);
                Entry typed = parseWriteValues(input, fields);
                Map<String, Value> attributes = new HashMap<>();
                for (Field field : fields) {
                    if (typed.containsKey(field.getFieldID())) {
                        attributes.put(field.getName(), typed.get(field.getFieldID()));
                    }
                }
                value = sdk.create(user, form, attributes);
                key = "class_id";
            }
            StringBuilder output = new StringBuilder("{");
            appendJsonString(output, key);
            output.append(':');
            appendJsonString(output, validateText(value, MAX_NAME_LENGTH));
            return output.append('}').toString();
        }
    }

    private static final class CreateEntryHandler extends ArapiHandler {
        CreateEntryHandler() {
            super("/v1/entries/create");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            List<Field> fields = loadFields(user, form);
            Entry values = parseWriteValues(input, fields);
            boolean diagnoseId = "true".equals(input.get("diagnose_entry_id"));
            String entryId = user.createEntry(form, values);
            return encodeCreateResult(entryId, diagnoseId);
        }
    }

    private static final class UpdateEntryHandler extends ArapiHandler {
        UpdateEntryHandler() {
            super("/v1/entries/update-checked");
        }

        @Override
        protected String execute(
            ARServerUser user,
            Map<String, String> input
        ) throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            String entryId = requiredText(
                input,
                "entry_id",
                MAX_NAME_LENGTH
            );
            long precondition = boundedLong(
                input,
                "precondition",
                1,
                MAX_TIMESTAMP
            );
            List<Field> fields = loadFields(user, form);
            Entry values = parseUpdateValues(input, fields);
            String fingerprint = requiredText(input, "values_fingerprint", 64);
            if (!fingerprint.matches("[0-9a-f]{64}")) throw new BadRequest();
            conditionallyUpdate(
                user,
                form,
                entryId,
                values,
                precondition,
                fingerprint,
                fields
            );
            return encodeWriteResult(entryId);
        }
    }

    private static final class VerifyEntryHandler extends ArapiHandler {
        VerifyEntryHandler() { super("/v1/entries/verify"); }

        @Override
        protected String execute(ARServerUser user, Map<String, String> input)
            throws ARException, BadRequest {
            String form = requiredText(input, "form", MAX_NAME_LENGTH);
            String entryId = requiredText(input, "entry_id", MAX_NAME_LENGTH);
            List<Field> fields = loadFields(user, form);
            Entry expected = parseUpdateValues(input, fields);
            int[] ids = expected.keySet().stream().mapToInt(Integer::intValue).sorted().toArray();
            Entry observed = user.getEntry(form, entryId, ids);
            List<String> matched = new ArrayList<>();
            List<String> differing = new ArrayList<>();
            List<String> unverified = new ArrayList<>();
            for (int id : ids) {
                Field field = fields.stream().filter(f -> f.getFieldID() == id)
                    .findFirst().orElseThrow(IllegalStateException::new);
                String name = field.getName().strip();
                // Diary writes append an item rather than replacing the complete value.
                if (!observed.containsKey(id) || DataType.DIARY.equals(DataType.toDataType(field.getDataType()))) {
                    unverified.add(name);
                    continue;
                }
                try {
                    if (DataType.NULL.equals(expected.get(id).getDataType())) {
                        Value actual = observed.get(id);
                        if (actual == null) unverified.add(name);
                        else if (DataType.NULL.equals(actual.getDataType())
                            && actual.getValue() == null) matched.add(name);
                        else differing.add(name);
                        continue;
                    }
                    (WriteValueSnapshot.equivalent(expected.get(id), observed.get(id))
                        ? matched : differing).add(name);
                } catch (IllegalArgumentException error) {
                    unverified.add(name);
                }
            }
            StringBuilder out = new StringBuilder("{\"entry_id\":");
            appendJsonString(out, entryId);
            out.append(",\"read_at\":");
            appendJsonString(out, java.time.Instant.now().toString());
            appendVerificationFields(out, "matched_fields", matched);
            appendVerificationFields(out, "differing_fields", differing);
            appendVerificationFields(out, "unverified_fields", unverified);
            return out.append('}').toString();
        }
    }

    private static void appendVerificationFields(StringBuilder out, String key, List<String> fields) {
        out.append(",\"").append(key).append("\":[");
        for (int i = 0; i < fields.size(); i++) {
            if (i > 0) out.append(',');
            appendJsonString(out, fields.get(i));
        }
        out.append(']');
    }

    private static <T> T withUser(
        Map<String, String> input,
        UserOperation<T> operation
    ) throws ARException, BadRequest, AdminRequired {
        String host = required(input, "host");
        int port = parsePort(required(input, "port"));
        String username = required(input, "username");
        String password = required(input, "password");
        String authentication = input.getOrDefault("authentication", "");
        ARServerUser user = new ARServerUser();
        try {
            user.setServer(host);
            user.setPort(port);
            user.setUser(username);
            user.setPassword(password);
            if (!authentication.isBlank()) {
                user.setAuthentication(authentication);
            }
            user.login();
            return operation.execute(user);
        } finally {
            user.logout();
            user.clear();
        }
    }

    private static List<Field> loadFields(
        ARServerUser user,
        String form
    ) throws ARException {
        List<Field> fields = new ArrayList<>(user.getListFieldObjects(form));
        if (fields.size() > MAX_FIELDS) {
            throw new IllegalStateException("field catalog is too large");
        }
        fields.sort(
            Comparator.comparingInt(Field::getFieldID)
                .thenComparing(Field::getName, String.CASE_INSENSITIVE_ORDER)
        );
        return fields;
    }

    private static long readServerTime(ARServerUser user)
        throws ARException {
        ServerInfoMap info = user.getServerInfo(
            new int[] {Constants.AR_SERVER_INFO_SERVER_TIME}
        );
        Value value = info.get(Constants.AR_SERVER_INFO_SERVER_TIME);
        if (value == null) {
            throw new IllegalStateException("server time is unavailable");
        }
        Object raw = value.getValue();
        long timestamp;
        if (raw instanceof Timestamp arTimestamp) {
            timestamp = arTimestamp.getValue();
        } else if (raw instanceof Number number) {
            timestamp = number.longValue();
        } else {
            throw new IllegalStateException("server time is invalid");
        }
        if (timestamp < 1 || timestamp > MAX_TIMESTAMP) {
            throw new IllegalStateException("server time is invalid");
        }
        return timestamp;
    }

    private static int[] includeModifiedDate(int[] selected) {
        for (int fieldId : selected) {
            if (fieldId == Constants.AR_CORE_MODIFIED_DATE) {
                return selected;
            }
        }
        int[] fields = new int[selected.length + 1];
        System.arraycopy(selected, 0, fields, 0, selected.length);
        fields[selected.length] = Constants.AR_CORE_MODIFIED_DATE;
        return fields;
    }

    private static long readModifiedDate(Entry entry) {
        Value value = entry.get(Constants.AR_CORE_MODIFIED_DATE);
        if (value == null) {
            throw new IllegalStateException("modified date is unavailable");
        }
        Object raw = value.getValue();
        long timestamp;
        if (raw instanceof Timestamp arTimestamp) {
            timestamp = arTimestamp.getValue();
        } else if (raw instanceof Number number) {
            timestamp = number.longValue();
        } else {
            throw new IllegalStateException("modified date is invalid");
        }
        if (timestamp < 1 || timestamp > MAX_TIMESTAMP) {
            throw new IllegalStateException("modified date is invalid");
        }
        return timestamp;
    }

    private static void conditionallyUpdate(
        ARServerUser user,
        String form,
        String entryId,
        Entry values,
        long precondition,
        String fingerprint,
        List<Field> fields
    ) throws ARException {
        synchronized (updateLock(form, entryId)) {
            int[] ids = values.keySet().stream().mapToInt(Integer::intValue).toArray();
            Entry current = user.getEntry(
                form,
                entryId,
                includeModifiedDate(ids)
            );
            long modifiedDate = readModifiedDate(current);
            if (modifiedDate != precondition) {
                throw new Conflict();
            }
            if (!fingerprint.equals(WriteValueSnapshot.fingerprint(current, fields, ids))) {
                throw new Conflict();
            }
            long getTime = readServerTime(user);
            if (getTime <= modifiedDate) {
                getTime = modifiedDate + 1;
            }
            user.setEntry(
                form,
                entryId,
                values,
                new Timestamp(getTime),
                Constants.AR_JOIN_SETOPTION_NONE
            );
        }
    }

    private static Object[] createUpdateLocks() {
        Object[] locks = new Object[UPDATE_LOCK_STRIPES];
        for (int index = 0; index < locks.length; index++) {
            locks[index] = new Object();
        }
        return locks;
    }

    private static Object updateLock(String form, String entryId) {
        int hash = 31 * form.hashCode() + entryId.hashCode();
        return UPDATE_LOCKS[Math.floorMod(hash, UPDATE_LOCKS.length)];
    }

    private static void checkClearField(List<Field> fields, int id) throws BadRequest {
        for (Field field : fields) {
            if (field.getFieldID() == id
                && field.getFieldOption() == Constants.AR_FIELD_OPTION_OPTIONAL
                && DataType.CHAR.equals(DataType.toDataType(field.getDataType()))) {
                return;
            }
        }
        throw new BadRequest();
    }

    private static Entry parseUpdateValues(Map<String, String> input, List<Field> fields)
        throws BadRequest {
        if (!"clear_char".equals(input.get("value_type_0"))) {
            return parseWriteValues(input, fields);
        }
        boundedInteger(input, "value_count", 1, 1);
        String name = requiredText(input, "field_0", MAX_NAME_LENGTH);
        int id = resolveField(indexFields(fields), name.toLowerCase(Locale.ROOT)).getFieldID();
        checkClearField(fields, id);
        Entry patch = new Entry();
        patch.put(id, new Value());
        return patch;
    }

    private static Entry parseWriteValues(
        Map<String, String> input,
        List<Field> fields
    ) throws BadRequest {
        int count = boundedInteger(
            input,
            "value_count",
            1,
            MAX_WRITE_FIELDS
        );
        Map<String, Field> byName = indexFields(fields);
        Map<String, Boolean> seen = new HashMap<>();
        Entry values = new Entry();
        for (int index = 0; index < count; index++) {
            String suffix = "_" + index;
            String name = requiredText(
                input,
                "field" + suffix,
                MAX_NAME_LENGTH
            );
            String canonical = name.toLowerCase(Locale.ROOT);
            if (seen.putIfAbsent(canonical, Boolean.TRUE) != null) {
                throw new BadRequest();
            }
            Field field = resolveField(byName, canonical);
            String valueType = requiredText(
                input,
                "value_type" + suffix,
                16
            );
            String rawValue = requiredRaw(
                input,
                "value" + suffix,
                MAX_WRITE_VALUE_LENGTH
            );
            values.put(
                field.getFieldID(),
                parseWriteValue(field, valueType, rawValue)
            );
        }
        return values;
    }

    private static Value parseWriteValue(
        Field field,
        String valueType,
        String rawValue
    ) throws BadRequest {
        DataType datatype = DataType.toDataType(field.getDataType());
        if (DataType.CHAR.equals(datatype)) {
            requireValueType(valueType, "string");
            return new Value(rawValue);
        }
        if (DataType.DIARY.equals(datatype)) {
            requireValueType(valueType, "string");
            return new Value(rawValue, DataType.DIARY);
        }
        if (
            DataType.INTEGER.equals(datatype)
            || DataType.ENUM.equals(datatype)
            || DataType.BITMASK.equals(datatype)
        ) {
            if ("boolean".equals(valueType)) {
                return new Value(parseBoolean(rawValue) ? 1 : 0);
            }
            requireValueType(valueType, "integer");
            return new Value(parseInteger(
                rawValue,
                Integer.MIN_VALUE,
                Integer.MAX_VALUE
            ));
        }
        if (DataType.REAL.equals(datatype)) {
            if (
                !"integer".equals(valueType)
                && !"number".equals(valueType)
            ) {
                throw new BadRequest();
            }
            return new Value(parseFiniteDouble(rawValue));
        }
        if (DataType.DECIMAL.equals(datatype)) {
            if (
                !"integer".equals(valueType)
                && !"number".equals(valueType)
            ) {
                throw new BadRequest();
            }
            try {
                return new Value(new BigDecimal(rawValue));
            } catch (NumberFormatException error) {
                throw new BadRequest();
            }
        }
        if (DataType.ULONG.equals(datatype)) {
            requireValueType(valueType, "integer");
            long number = parseLong(rawValue, 0, Long.MAX_VALUE);
            return new Value(number, DataType.ULONG);
        }
        if (DataType.TIME.equals(datatype)) {
            requireValueType(valueType, "integer");
            long number = parseLong(rawValue, 0, MAX_TIMESTAMP);
            return new Value(new Timestamp(number));
        }
        if (DataType.DATE.equals(datatype)) {
            requireValueType(valueType, "integer");
            return new Value(new DateInfo(parseInteger(
                rawValue,
                0,
                Integer.MAX_VALUE
            )));
        }
        if (DataType.TIME_OF_DAY.equals(datatype)) {
            requireValueType(valueType, "integer");
            return new Value(new Time(parseLong(rawValue, 0, 86_399)));
        }
        throw new BadRequest();
    }

    private static void requireValueType(
        String actual,
        String expected
    ) throws BadRequest {
        if (!expected.equals(actual)) {
            throw new BadRequest();
        }
    }

    private static double parseFiniteDouble(String value)
        throws BadRequest {
        try {
            double parsed = Double.parseDouble(value);
            if (!Double.isFinite(parsed)) {
                throw new BadRequest();
            }
            return parsed;
        } catch (NumberFormatException error) {
            throw new BadRequest();
        }
    }

    private static FieldSelection selectFields(
        List<Field> fields,
        String encodedNames,
        int maximum
    ) throws BadRequest {
        List<String> names = splitList(encodedNames, maximum);
        Map<String, Field> byName = indexFields(fields);
        int[] ids = new int[names.size()];
        for (int index = 0; index < names.size(); index++) {
            Field field = resolveField(
                byName,
                names.get(index).toLowerCase(Locale.ROOT)
            );
            ids[index] = field.getFieldID();
            names.set(index, field.getName().strip());
        }
        return new FieldSelection(names, ids);
    }

    private static List<SortInfo> parseSort(
        String encodedSort,
        List<Field> fields
    ) throws BadRequest {
        if (encodedSort.isBlank()) {
            return List.of();
        }
        List<String> parts = splitList(encodedSort, MAX_SORT_FIELDS);
        Map<String, Field> byName = indexFields(fields);
        List<SortInfo> result = new ArrayList<>();
        for (String part : parts) {
            int separator = part.lastIndexOf('.');
            if (separator < 1 || separator == part.length() - 1) {
                throw new BadRequest();
            }
            String name = part.substring(0, separator);
            String direction = part.substring(separator + 1);
            Field field = resolveField(
                byName,
                name.toLowerCase(Locale.ROOT)
            );
            int order;
            if ("asc".equals(direction)) {
                order = Constants.AR_SORT_ASCENDING;
            } else if ("desc".equals(direction)) {
                order = Constants.AR_SORT_DESCENDING;
            } else {
                throw new BadRequest();
            }
            result.add(new SortInfo(field.getFieldID(), order));
        }
        return result;
    }

    private static QualifierInfo matchAllQualification(
        ARServerUser user,
        String form,
        List<Field> fields
    ) throws ARException, BadRequest {
        Field requestId = null;
        for (Field field : fields) {
            if (field.getFieldID() == 1) {
                requestId = field;
                break;
            }
        }
        if (requestId == null) {
            throw new BadRequest();
        }
        String fieldName = requestId.getName()
            .replace("\\", "\\\\")
            .replace("'", "\\'");
        return user.parseQualification(
            form,
            "'" + fieldName + "' != $NULL$"
        );
    }

    private static Map<String, Field> indexFields(List<Field> fields) {
        Map<String, Field> byName = new HashMap<>();
        for (Field field : fields) {
            String canonical = field.getName()
                .strip()
                .toLowerCase(Locale.ROOT);
            if (byName.containsKey(canonical)) {
                byName.put(canonical, null);
            } else {
                byName.put(canonical, field);
            }
        }
        return byName;
    }

    private static Field resolveField(
        Map<String, Field> byName,
        String canonical
    ) throws BadRequest {
        if (!byName.containsKey(canonical)) {
            throw new BadRequest();
        }
        Field field = byName.get(canonical);
        if (field == null) {
            throw new AmbiguousField();
        }
        return field;
    }

    private static List<String> splitList(String value, int maximum)
        throws BadRequest {
        if (value.isBlank()) {
            throw new BadRequest();
        }
        String[] rawParts = value.split(",", -1);
        if (rawParts.length > maximum) {
            throw new BadRequest();
        }
        List<String> parts = new ArrayList<>();
        Map<String, Boolean> seen = new HashMap<>();
        for (String raw : rawParts) {
            String part = validateText(raw, MAX_NAME_LENGTH);
            String canonical = part.toLowerCase(Locale.ROOT);
            if (seen.putIfAbsent(canonical, Boolean.TRUE) != null) {
                throw new BadRequest();
            }
            parts.add(part);
        }
        return parts;
    }

    private static Map<String, String> readFormBody(HttpExchange exchange)
        throws IOException, BadRequest {
        String contentType = exchange.getRequestHeaders().getFirst(
            "Content-Type"
        );
        if (
            contentType == null
            || !contentType.toLowerCase(Locale.ROOT).startsWith(
                "application/x-www-form-urlencoded"
            )
        ) {
            throw new BadRequest();
        }
        byte[] body = exchange.getRequestBody().readNBytes(
            MAX_BODY_BYTES + 1
        );
        if (body.length > MAX_BODY_BYTES) {
            throw new BadRequest();
        }
        String encoded = new String(body, StandardCharsets.UTF_8);
        Map<String, String> values = new HashMap<>();
        for (String pair : encoded.split("&")) {
            if (pair.isEmpty()) {
                continue;
            }
            int separator = pair.indexOf('=');
            if (separator < 1) {
                throw new BadRequest();
            }
            String key = decode(pair.substring(0, separator));
            String value = decode(pair.substring(separator + 1));
            if (values.putIfAbsent(key, value) != null) {
                throw new BadRequest();
            }
        }
        return values;
    }

    private static String required(Map<String, String> values, String key)
        throws BadRequest {
        String value = values.get(key);
        if (value == null || value.isBlank()) {
            throw new BadRequest();
        }
        if (
            "host".equals(key)
            && !"127.0.0.1".equals(value)
            && !"::1".equals(value)
            && !"localhost".equals(value)
        ) {
            throw new BadRequest();
        }
        return value;
    }

    private static String requiredText(
        Map<String, String> values,
        String key,
        int maximumLength
    ) throws BadRequest {
        String value = values.get(key);
        if (value == null) {
            throw new BadRequest();
        }
        return validateText(value, maximumLength);
    }

    private static String requiredRaw(
        Map<String, String> values,
        String key,
        int maximumLength
    ) throws BadRequest {
        String value = values.get(key);
        if (value == null || value.length() > maximumLength) {
            throw new BadRequest();
        }
        return value;
    }

    private static String requiredSql(
        Map<String, String> values,
        String key,
        int maximumLength
    ) throws BadRequest {
        String value = values.get(key);
        if (value == null) {
            throw new BadRequest();
        }
        String stripped = value.strip();
        if (stripped.isEmpty() || stripped.length() > maximumLength) {
            throw new BadRequest();
        }
        for (int index = 0; index < stripped.length(); index++) {
            char character = stripped.charAt(index);
            if (
                (character < 0x20
                    && character != '\n'
                    && character != '\r'
                    && character != '\t')
                || character == 0x7f
            ) {
                throw new BadRequest();
            }
        }
        return stripped;
    }

    private static boolean isReadOnlySql(String sql) {
        if (
            sql.indexOf(';') >= 0
            || sql.indexOf('$') >= 0
            || sql.contains("--")
            || sql.contains("/*")
            || sql.contains("*/")
        ) {
            return false;
        }
        List<String> tokens = sqlTokens(sql);
        if (tokens.isEmpty()) {
            return false;
        }
        String first = tokens.get(0);
        if (!"select".equals(first) && !"with".equals(first)) {
            return false;
        }
        List<String> forbidden = List.of(
            "alter",
            "analyze",
            "call",
            "comment",
            "copy",
            "create",
            "delete",
            "do",
            "drop",
            "execute",
            "grant",
            "insert",
            "into",
            "lock",
            "merge",
            "operator",
            "refresh",
            "reindex",
            "revoke",
            "set",
            "truncate",
            "update",
            "vacuum"
        );
        for (String token : tokens) {
            if (forbidden.contains(token)) {
                return false;
            }
        }
        return true;
    }

    private static List<String> sqlTokens(String sql) {
        List<String> tokens = new ArrayList<>();
        StringBuilder token = new StringBuilder();
        boolean singleQuoted = false;
        boolean doubleQuoted = false;
        for (int index = 0; index < sql.length(); index++) {
            char character = sql.charAt(index);
            if (singleQuoted) {
                if (character == '\'' && index + 1 < sql.length()
                    && sql.charAt(index + 1) == '\'') {
                    index++;
                } else if (character == '\'') {
                    singleQuoted = false;
                }
                continue;
            }
            if (doubleQuoted) {
                if (character == '"' && index + 1 < sql.length()
                    && sql.charAt(index + 1) == '"') {
                    index++;
                } else if (character == '"') {
                    doubleQuoted = false;
                }
                continue;
            }
            if (character == '\'') {
                flushSqlToken(tokens, token);
                singleQuoted = true;
            } else if (character == '"') {
                flushSqlToken(tokens, token);
                doubleQuoted = true;
            } else if (Character.isLetterOrDigit(character)
                || character == '_') {
                token.append(Character.toLowerCase(character));
            } else {
                flushSqlToken(tokens, token);
            }
        }
        flushSqlToken(tokens, token);
        if (singleQuoted || doubleQuoted) {
            return List.of();
        }
        return tokens;
    }

    private static void flushSqlToken(
        List<String> tokens,
        StringBuilder token
    ) {
        if (token.length() > 0) {
            tokens.add(token.toString());
            token.setLength(0);
        }
    }

    private static String optionalText(
        Map<String, String> values,
        String key,
        int maximumLength
    ) throws BadRequest {
        String value = values.getOrDefault(key, "");
        if (value.isBlank()) {
            return "";
        }
        return validateText(value, maximumLength);
    }

    private static String validateText(String value, int maximumLength)
        throws BadRequest {
        String stripped = value.strip();
        if (
            stripped.isEmpty()
            || stripped.length() > maximumLength
            || containsControlCharacters(stripped)
        ) {
            throw new BadRequest();
        }
        return stripped;
    }

    private static boolean containsControlCharacters(String value) {
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character < 0x20 || character == 0x7f) {
                return true;
            }
        }
        return false;
    }

    private static int parsePort(String value) throws BadRequest {
        return parseInteger(value, 1, 65_535);
    }

    private static int boundedInteger(
        Map<String, String> values,
        String key,
        int minimum,
        int maximum
    ) throws BadRequest {
        String value = values.get(key);
        if (value == null) {
            throw new BadRequest();
        }
        return parseInteger(value, minimum, maximum);
    }

    private static long boundedLong(
        Map<String, String> values,
        String key,
        long minimum,
        long maximum
    ) throws BadRequest {
        String value = values.get(key);
        if (value == null) {
            throw new BadRequest();
        }
        return parseLong(value, minimum, maximum);
    }

    private static int parseInteger(
        String value,
        int minimum,
        int maximum
    ) throws BadRequest {
        try {
            int parsed = Integer.parseInt(value);
            if (parsed < minimum || parsed > maximum) {
                throw new BadRequest();
            }
            return parsed;
        } catch (NumberFormatException error) {
            throw new BadRequest();
        }
    }

    private static long parseLong(
        String value,
        long minimum,
        long maximum
    ) throws BadRequest {
        try {
            long parsed = Long.parseLong(value);
            if (parsed < minimum || parsed > maximum) {
                throw new BadRequest();
            }
            return parsed;
        } catch (NumberFormatException error) {
            throw new BadRequest();
        }
    }

    private static boolean parseBoolean(String value) throws BadRequest {
        if ("true".equals(value)) {
            return true;
        }
        if ("false".equals(value)) {
            return false;
        }
        throw new BadRequest();
    }

    private static String decode(String value) throws BadRequest {
        try {
            return URLDecoder.decode(value, StandardCharsets.UTF_8);
        } catch (IllegalArgumentException error) {
            throw new BadRequest();
        }
    }

    private static String encodeForms(List<String> forms) {
        StringBuilder output = new StringBuilder();
        output.append("{\"forms\":[");
        for (int index = 0; index < forms.size(); index++) {
            if (index > 0) {
                output.append(',');
            }
            appendJsonString(output, forms.get(index));
        }
        output.append("],\"total\":").append(forms.size()).append('}');
        return output.toString();
    }

    private static String encodeSqlRows(
        List<List<Value>> rows,
        int limit,
        int columnCount
    ) {
        boolean truncated = rows.size() > limit;
        int returned = Math.min(rows.size(), limit);
        StringBuilder output = new StringBuilder();
        output.append("{\"rows\":[");
        for (int rowIndex = 0; rowIndex < returned; rowIndex++) {
            if (rowIndex > 0) {
                output.append(',');
            }
            List<Value> row = rows.get(rowIndex);
            if (row == null || row.size() != columnCount) {
                throw new IllegalStateException(
                    "ARAPI returned an unexpected SQL row shape"
                );
            }
            output.append('[');
            for (int columnIndex = 0; columnIndex < row.size(); columnIndex++) {
                if (columnIndex > 0) {
                    output.append(',');
                }
                Value value = row.get(columnIndex);
                appendJsonValue(
                    output,
                    value == null ? null : value.getValue()
                );
            }
            output.append(']');
        }
        output.append("],\"truncated\":").append(truncated).append('}');
        return output.toString();
    }

    private static String encodeArapiError(ARException error) {
        StringBuilder output = new StringBuilder();
        output.append("{\"error\":\"ARAPI operation failed\",\"codes\":[");
        List<StatusInfo> statuses = error.getLastStatus();
        if (statuses != null) {
            for (int index = 0; index < statuses.size(); index++) {
                if (index > 0) {
                    output.append(',');
                }
                output.append(statuses.get(index).getMessageNum());
            }
        }
        output.append("]}");
        return output.toString();
    }

    private static boolean hasArapiError(
        ARException error,
        int expected
    ) {
        List<StatusInfo> statuses = error.getLastStatus();
        if (statuses == null) {
            return false;
        }
        for (StatusInfo status : statuses) {
            if (status.getMessageNum() == expected) {
                return true;
            }
        }
        return false;
    }

    private static String encodeFields(List<Field> fields) {
        StringBuilder output = new StringBuilder();
        output.append("{\"fields\":[");
        for (int index = 0; index < fields.size(); index++) {
            if (index > 0) {
                output.append(',');
            }
            Field field = fields.get(index);
            output.append("{\"id\":").append(field.getFieldID());
            output.append(",\"name\":");
            appendJsonString(output, field.getName().strip());
            output.append(",\"datatype\":");
            appendJsonString(output, dataTypeName(field.getDataType()));
            output.append('}');
        }
        output.append("],\"total\":").append(fields.size()).append('}');
        return output.toString();
    }

    private static void appendViewIdentity(StringBuilder out, View view) {
        if (view == null || view.getVUIId() <= 0 || view.getName() == null
            || view.getName().isBlank() || view.getName().length() > MAX_NAME_LENGTH
            || containsControlCharacters(view.getName())) {
            throw new IllegalStateException("invalid view identity");
        }
        out.append("{\"id\":").append(view.getVUIId()).append(",\"name\":");
        appendJsonString(out, view.getName().strip());
        out.append(",\"locale\":");
        appendJsonValue(out, view.getLocale());
        out.append(",\"view_type\":");
        appendDefinitionCode(out, view.getVUIType(), "AR_VUI_TYPE_");
    }

    private static String encodeViewDefinition(View view, List<Field> fields) {
        StringBuilder out = new StringBuilder();
        appendViewIdentity(out, view);
        out.append(",\"properties\":");
        if (view.getDisplayProperties() == null) throw new IllegalStateException("view properties unavailable");
        appendDisplayProperties(out, view.getDisplayProperties());
        out.append(",\"fields\":[");
        fields = new ArrayList<>(fields);
        fields.sort(Comparator.comparingInt(Field::getFieldID));
        for (int i = 0; i < fields.size(); i++) {
            if (i > 0) out.append(',');
            Field field = fields.get(i);
            if (field.getDisplayInstance() == null) throw new IllegalStateException("field display instances unavailable");
            out.append("{\"id\":").append(field.getFieldID()).append(",\"name\":");
            appendJsonString(out, field.getName().strip());
            out.append(",\"datatype\":");
            appendJsonString(out, dataTypeName(field.getDataType()));
            out.append(",\"present_in_view\":").append(field.getDisplayInstance().containsKey(view.getVUIId()));
            out.append(",\"shared_properties\":");
            appendDisplayProperties(out, field.getDisplayInstance().get(0));
            out.append(",\"view_properties\":");
            appendDisplayProperties(out, field.getDisplayInstance().get(view.getVUIId()));
            out.append('}');
        }
        return out.append("]}").toString();
    }

    private static Map<Integer, String> displayPropertyNames() {
        Map<Integer, String> result = new HashMap<>();
        for (java.lang.reflect.Field constant : Constants.class.getFields()) {
            if (constant.getName().startsWith("AR_DPROP_") && constant.getType() == int.class) {
                try {
                    result.merge(constant.getInt(null), constant.getName(),
                        (left, right) -> left.compareTo(right) <= 0 ? left : right);
                } catch (IllegalAccessException exc) {
                    throw new IllegalStateException("cannot read ARAPI display constant", exc);
                }
            }
        }
        return Map.copyOf(result);
    }

    private static boolean supportedDisplayProperty(String name) {
        if (name == null) return false;
        if (Set.of("AR_DPROP_BBOX", "AR_DPROP_VISIBLE", "AR_DPROP_ENABLE",
            "AR_DPROP_LABEL", "AR_DPROP_LABEL_BBOX", "AR_DPROP_DATA_BBOX",
            "AR_DPROP_DATA_ROWS", "AR_DPROP_FIELD_CUSTOMSTYLE",
            "AR_DPROP_CHARFIELD_DISPLAY_TYPE", "AR_DPROP_MANAGE_EXPAND_BOX",
            "AR_DPROP_DISPLAY_PARENT", "AR_DPROP_TAB_ORDER", "AR_DPROP_VIEW_RTL",
            "AR_DPROP_AUTO_LAYOUT", "AR_DPROP_LAYOUT_POLICY",
            "AR_DPROP_DESKTOP_VISIBLE", "AR_DPROP_TABLET_VISIBLE", "AR_DPROP_MOBILE_VISIBLE"
        ).contains(name)) return true;
        return name.startsWith("AR_DPROP_PROGRESSIVE_")
            || name.startsWith("AR_DPROP_PADDING_") || name.startsWith("AR_DPROP_MARGIN_")
            || name.startsWith("AR_DPROP_ALIGN_PANEL_ITEM_");
    }

    private static void appendDisplayProperties(StringBuilder out, Map<Integer, Value> properties) {
        if (properties == null) properties = Map.of();
        if (properties.size() > 512) throw new IllegalStateException("display property list is too large");
        out.append('[');
        int index = 0;
        for (Map.Entry<Integer, Value> entry : new java.util.TreeMap<>(properties).entrySet()) {
            if (index++ > 0) out.append(',');
            String name = DISPLAY_PROPERTY_NAMES.get(entry.getKey());
            Value value = entry.getValue();
            Object raw = value == null ? null : value.getValue();
            String datatype = value == null || value.getDataType() == null ? null : dataTypeName(value.getDataType().toInt());
            out.append("{\"id\":").append(entry.getKey()).append(",\"name\":");
            appendJsonValue(out, name);
            out.append(",\"value\":");
            appendMetadataValue(out, supportedDisplayProperty(name) ? raw : new Object(), datatype);
            out.append(",\"value_symbol\":");
            String symbol = null;
            if ("AR_DPROP_ENABLE".equals(name) && raw instanceof Integer code) {
                symbol = switch (code) {
                    case 0 -> "AR_DVAL_ENABLE_DEFAULT";
                    case 1 -> "AR_DVAL_ENABLE_READ_ONLY";
                    case 2 -> "AR_DVAL_ENABLE_READ_WRITE";
                    case 3 -> "AR_DVAL_ENABLE_DISABLE";
                    default -> null;
                };
            }
            if ("AR_DPROP_CHARFIELD_DISPLAY_TYPE".equals(name) && raw instanceof Integer code) {
                symbol = switch (code) {
                    case 0 -> "AR_DVAL_CHARFIELD_EDIT";
                    case 1 -> "AR_DVAL_CHARFIELD_DROPDOWN";
                    case 2 -> "AR_DVAL_CHARFIELD_MASKED";
                    case 3 -> "AR_DVAL_CHARFIELD_FILE";
                    case 4 -> "AR_DVAL_CHARFIELD_RICH_TEXT";
                    case 5 -> "AR_DVAL_CHARFIELD_RICH_TEXT_ADV";
                    case 6 -> "AR_DVAL_CHARFIELD_EMAIL";
                    case 7 -> "AR_DVAL_CHARFIELD_PHONE";
                    case 8 -> "AR_DVAL_CHARFIELD_THUMBNAIL";
                    case 9 -> "AR_DVAL_CHARFIELD_ADVANCE_RICH_TEXT";
                    default -> null;
                };
            }
            if ("AR_DPROP_MANAGE_EXPAND_BOX".equals(name) && raw instanceof Integer code) {
                symbol = switch (code) {
                    case 0 -> "AR_DVAL_EXPAND_BOX_DEFAULT";
                    case 1 -> "AR_DVAL_EXPAND_BOX_HIDE";
                    case 2 -> "AR_DVAL_EXPAND_BOX_SHOW";
                    default -> null;
                };
            }
            appendJsonValue(out, symbol);
            out.append('}');
            if (out.length() > MAX_RESPONSE_BYTES) throw new IllegalStateException("view metadata response is too large");
        }
        out.append(']');
    }

    private static String encodeFieldDefinition(Field field) {
        if (field == null || field.getName() == null || field.getName().isBlank()
            || field.getName().length() > MAX_NAME_LENGTH
            || containsControlCharacters(field.getName())) {
            throw new IllegalStateException("ARAPI returned an invalid field");
        }
        StringBuilder out = new StringBuilder();
        out.append("{\"id\":").append(field.getFieldID()).append(",\"name\":");
        appendJsonString(out, field.getName().strip());
        out.append(",\"datatype\":");
        appendJsonString(out, dataTypeName(field.getDataType()));
        out.append(",\"field_type\":");
        appendDefinitionCode(out, field.getFieldType(), "AR_FIELD_TYPE_");
        out.append(",\"option\":");
        appendDefinitionCode(out, field.getFieldOption(), "AR_FIELD_OPTION_");
        out.append(",\"create_mode\":");
        appendDefinitionCode(out, field.getCreateMode(), "AR_FIELD_", "_AT_CREATE");
        out.append(",\"set_field_options\":").append(field.getSetFieldOptions());
        out.append(",\"audit_option\":").append(field.getAuditOption());
        out.append(",\"default_value\":");
        Value defaultValue = field.getDefaultValue();
        appendMetadataValue(out, defaultValue == null ? null : defaultValue.getValue(),
            defaultValue == null || defaultValue.getDataType() == null
                ? null : dataTypeName(defaultValue.getDataType().toInt()));
        out.append(",\"limits\":");
        appendFieldLimits(out, field);
        out.append(",\"permissions\":[");
        List<PermissionInfo> permissions = field.getPermissions();
        if (permissions == null) {
            throw new IllegalStateException("ARAPI returned no field permissions");
        }
        if (permissions.size() > 4096) {
            throw new IllegalStateException("field permission list is too large");
        }
        permissions = new ArrayList<>(permissions);
        permissions.sort(Comparator.comparingInt(PermissionInfo::getGroupID));
        for (int i = 0; i < permissions.size(); i++) {
            if (i > 0) out.append(',');
            PermissionInfo permission = permissions.get(i);
            out.append("{\"group_id\":").append(permission.getGroupID());
            out.append(",\"permission\":{\"code\":").append(permission.getPermissionValue());
            out.append(",\"name\":");
            String name = switch (permission.getPermissionValue()) {
                case 0 -> "AR_PERMISSIONS_NONE";
                case 1 -> "AR_PERMISSIONS_VIEW";
                case 2 -> "AR_PERMISSIONS_CHANGE";
                default -> null;
            };
            appendJsonValue(out, name);
            out.append("}}");
        }
        return out.append("]}").toString();
    }

    private static void appendDefinitionCode(StringBuilder out, int code, String prefix) {
        appendDefinitionCode(out, code, prefix, "");
    }

    private static void appendDefinitionCode(StringBuilder out, int code, String prefix, String suffix) {
        out.append("{\"code\":").append(code).append(",\"name\":");
        String name = null;
        for (java.lang.reflect.Field constant : Constants.class.getFields()) {
            if (constant.getName().startsWith(prefix) && constant.getName().endsWith(suffix)
                && constant.getType() == int.class) {
                try {
                    if (constant.getInt(null) == code
                        && (name == null || constant.getName().compareTo(name) < 0)) {
                        name = constant.getName();
                    }
                } catch (IllegalAccessException exc) {
                    throw new IllegalStateException("cannot read ARAPI constant", exc);
                }
            }
        }
        appendJsonValue(out, name);
        out.append('}');
    }

    private static void appendMetadataValue(StringBuilder out, Object raw, String datatype) {
        Object scalar = raw;
        if (raw instanceof BigDecimal decimal) scalar = decimal.toPlainString();
        else if (raw instanceof Timestamp timestamp) scalar = timestamp.getValue();
        else if (raw instanceof DateInfo date) scalar = date.getValue();
        else if (raw instanceof Time time) scalar = time.getValue();
        boolean coordinates = "COORDS".equals(datatype) && raw instanceof List<?> points
            && points.size() <= 16 && points.stream().allMatch(CoordinateInfo.class::isInstance);
        boolean supported = coordinates || scalar == null || scalar instanceof Boolean
            || scalar instanceof Byte || scalar instanceof Short
            || scalar instanceof Integer || scalar instanceof Long
            || (scalar instanceof String text && text.length() <= 8192)
            || (scalar instanceof Double number && Double.isFinite(number))
            || (scalar instanceof Float number && Float.isFinite(number));
        out.append("{\"status\":");
        appendJsonString(out, raw == null ? "unset" : supported ? "present" : "unsupported");
        out.append(",\"datatype\":");
        appendJsonValue(out, datatype);
        out.append(",\"value\":");
        if (coordinates && raw instanceof List<?> points) {
            out.append('[');
            for (int i = 0; i < points.size(); i++) {
                if (i > 0) out.append(',');
                CoordinateInfo point = (CoordinateInfo) points.get(i);
                out.append("{\"x\":").append(point.getXCoordinate());
                out.append(",\"y\":").append(point.getYCoordinate()).append('}');
            }
            out.append(']');
        } else appendJsonValue(out, supported ? scalar : null);
        out.append('}');
    }

    private static void appendFieldLimits(StringBuilder out, Field field) {
        Object limits = field.getFieldLimit();
        // Only explicit, side-effect-free getters are eligible. Never serialize
        // arbitrary ARAPI objects or invoke a getter supplied by a caller.
        String[] getters = switch (dataTypeName(field.getDataType())) {
            case "CHAR" -> new String[]{"MaxLength", "LengthUnits", "Pattern",
                "StorageOptionForCLOB", "QBEMatch", "FullTextOption"};
            case "INTEGER" -> new String[]{"LowRange", "HighRange"};
            case "REAL", "DECIMAL" -> new String[]{"LowRange", "HighRange", "Precision"};
            case "CURRENCY" -> new String[]{"LowRange", "HighRange", "Precision",
                "Allowable", "Functional"};
            case "ATTACHMENT" -> new String[]{"MaxSize", "AttachType", "FullTextOption"};
            case "ENUM" -> new String[]{"ListStyle"};
            default -> new String[0];
        };
        String status = getters.length == 0 ? "unsupported" : "supported";
        if ("CURRENCY".equals(dataTypeName(field.getDataType()))) status = "partial";
        if (limits == null) status = "unsupported";
        StringBuilder properties = new StringBuilder();
        if (limits != null) {
            for (String getter : getters) {
                Object value;
                try {
                    value = limits.getClass().getMethod("get" + getter).invoke(limits);
                } catch (NoSuchMethodException exc) {
                    status = "partial";
                    value = new Object();
                } catch (ReflectiveOperationException exc) {
                    throw new IllegalStateException("cannot read ARAPI field limit", exc);
                }
                if (properties.length() > 0) properties.append(',');
                String property = getter.replaceAll("([A-Z]+)([A-Z][a-z])", "$1_$2")
                    .replaceAll("([a-z0-9])([A-Z])", "$1_$2")
                    .toLowerCase(Locale.ROOT);
                appendJsonString(properties, property);
                properties.append(':');
                String datatype = value instanceof BigDecimal ? "DECIMAL"
                    : value instanceof Number ? (value instanceof Double || value instanceof Float ? "REAL" : "INTEGER")
                    : value instanceof String ? "CHAR" : null;
                appendMetadataValue(properties, value, datatype);
            }
        }
        out.append("{\"status\":");
        appendJsonString(out, status);
        out.append(",\"properties\":{").append(properties).append("}}");
    }

    private static String encodeFieldSelectionValues(Field field) {
        if (field == null) {
            throw new IllegalStateException("ARAPI returned no field");
        }
        String name = field.getName();
        if (
            name == null
            || name.isBlank()
            || name.length() > MAX_NAME_LENGTH
            || containsControlCharacters(name)
        ) {
            throw new IllegalStateException("ARAPI returned an invalid field");
        }
        StringBuilder output = new StringBuilder();
        output.append("{\"id\":").append(field.getFieldID());
        output.append(",\"name\":");
        appendJsonString(output, name.strip());
        output.append(",\"datatype\":");
        appendJsonString(output, dataTypeName(field.getDataType()));

        if (!DataType.ENUM.equals(DataType.toDataType(field.getDataType()))) {
            output.append(",\"selection_style\":null,\"values\":[]}");
            return output.toString();
        }
        if (!(field.getFieldLimit() instanceof SelectionFieldLimit limit)) {
            throw new IllegalStateException(
                "ARAPI returned no selection-field limit"
            );
        }

        String selectionStyle;
        if (limit.getListStyle() == SelectionFieldLimit.REGULAR) {
            selectionStyle = "regular";
        } else if (limit.getListStyle() == SelectionFieldLimit.CUSTOM) {
            selectionStyle = "custom";
        } else {
            throw new IllegalStateException(
                "ARAPI returned an invalid selection style"
            );
        }
        List<EnumItem> values = limit.getValues();
        if (values == null) {
            values = List.of();
        }
        if (values.size() > MAX_SELECTION_VALUES) {
            throw new IllegalStateException(
                "ARAPI returned too many selection values"
            );
        }
        Set<Integer> numbers = new HashSet<>();
        output.append(",\"selection_style\":");
        appendJsonString(output, selectionStyle);
        output.append(",\"values\":[");
        for (int index = 0; index < values.size(); index++) {
            EnumItem item = values.get(index);
            if (item == null) {
                throw new IllegalStateException(
                    "ARAPI returned an invalid selection value"
                );
            }
            int number = item.getEnumItemNumber();
            String label = item.getEnumItemName();
            if (
                !numbers.add(number)
                || label == null
                || label.isBlank()
                || label.length() > MAX_NAME_LENGTH
                || containsControlCharacters(label)
            ) {
                throw new IllegalStateException(
                    "ARAPI returned an invalid selection value"
                );
            }
            if (index > 0) {
                output.append(',');
            }
            output.append("{\"number\":").append(number);
            output.append(",\"label\":");
            appendJsonString(output, label.strip());
            output.append('}');
        }
        output.append("]}");
        return output.toString();
    }

    private static String encodeFieldMenuMetadata(Field field) {
        if (field == null) {
            throw new IllegalStateException("ARAPI returned no field");
        }
        String name = field.getName();
        if (
            name == null
            || name.isBlank()
            || name.length() > MAX_NAME_LENGTH
            || containsControlCharacters(name)
        ) {
            throw new IllegalStateException("ARAPI returned an invalid field");
        }
        StringBuilder output = new StringBuilder();
        output.append("{\"id\":").append(field.getFieldID());
        output.append(",\"name\":");
        appendJsonString(output, name.strip());
        output.append(",\"datatype\":");
        appendJsonString(output, dataTypeName(field.getDataType()));

        if (
            !DataType.CHAR.equals(DataType.toDataType(field.getDataType()))
            || !(field.getFieldLimit() instanceof CharacterFieldLimit limit)
        ) {
            output.append(
                ",\"has_menu\":false,\"menu_name\":null,"
                    + "\"menu_style\":null}"
            );
            return output.toString();
        }

        String menuName = limit.getCharMenu();
        if (menuName == null || menuName.isBlank()) {
            output.append(
                ",\"has_menu\":false,\"menu_name\":null,"
                    + "\"menu_style\":null}"
            );
            return output.toString();
        }
        if (
            menuName.length() > MAX_NAME_LENGTH
            || containsControlCharacters(menuName)
        ) {
            throw new IllegalStateException(
                "ARAPI returned an invalid character menu"
            );
        }
        String menuStyle;
        if (limit.getMenuStyle() == Constants.AR_MENU_APPEND) {
            menuStyle = "append";
        } else if (limit.getMenuStyle() == Constants.AR_MENU_OVERWRITE) {
            menuStyle = "overwrite";
        } else {
            throw new IllegalStateException(
                "ARAPI returned an invalid character menu style"
            );
        }
        output.append(",\"has_menu\":true,\"menu_name\":");
        appendJsonString(output, menuName.strip());
        output.append(",\"menu_style\":");
        appendJsonString(output, menuStyle);
        output.append('}');
        return output.toString();
    }

    private static String encodeFieldMenuValuesWithoutMenu(
        Field field,
        int limit
    ) {
        StringBuilder output = beginFieldMenuValues(field);
        output.append(",\"has_menu\":false,\"menu_name\":null,");
        output.append("\"menu_style\":null,\"menu_type\":null,");
        output.append("\"values\":[],\"limit\":").append(limit);
        output.append(",\"truncated\":false}");
        return output.toString();
    }

    private static String encodeFieldMenuValues(
        Field field,
        CharacterFieldLimit fieldLimit,
        Menu menu,
        List<MenuItem> expanded,
        int limit
    ) {
        String menuName = fieldLimit.getCharMenu();
        if (
            menuName == null
            || menuName.isBlank()
            || menuName.length() > MAX_NAME_LENGTH
            || containsControlCharacters(menuName)
        ) {
            throw new IllegalStateException(
                "ARAPI returned an invalid character menu"
            );
        }
        String menuStyle = characterMenuStyle(fieldLimit);
        String menuType = characterMenuType(menu.getMenuType());
        List<ExpandedMenuValue> values = new ArrayList<>();
        Set<MenuItem> visited = java.util.Collections.newSetFromMap(
            new IdentityHashMap<>()
        );
        appendExpandedMenuValues(
            expanded == null ? List.of() : expanded,
            List.of(),
            values,
            limit + 1,
            visited,
            0
        );
        boolean truncated = values.size() > limit;
        int returned = Math.min(values.size(), limit);

        StringBuilder output = beginFieldMenuValues(field);
        output.append(",\"has_menu\":true,\"menu_name\":");
        appendJsonString(output, menuName.strip());
        output.append(",\"menu_style\":");
        appendJsonString(output, menuStyle);
        output.append(",\"menu_type\":");
        appendJsonString(output, menuType);
        output.append(",\"values\":[");
        for (int index = 0; index < returned; index++) {
            if (index > 0) {
                output.append(',');
            }
            ExpandedMenuValue value = values.get(index);
            output.append("{\"label\":");
            appendJsonString(output, value.label);
            output.append(",\"value\":");
            appendJsonString(output, value.value);
            output.append(",\"path\":[");
            for (int pathIndex = 0; pathIndex < value.path.size(); pathIndex++) {
                if (pathIndex > 0) {
                    output.append(',');
                }
                appendJsonString(output, value.path.get(pathIndex));
            }
            output.append("]}");
        }
        output.append("],\"limit\":").append(limit);
        output.append(",\"truncated\":").append(truncated).append('}');
        return output.toString();
    }

    private static StringBuilder beginFieldMenuValues(Field field) {
        validateMenuField(field);
        StringBuilder output = new StringBuilder();
        output.append("{\"id\":").append(field.getFieldID());
        output.append(",\"name\":");
        appendJsonString(output, field.getName().strip());
        output.append(",\"datatype\":");
        appendJsonString(output, dataTypeName(field.getDataType()));
        return output;
    }

    private static CharacterFieldLimit characterFieldLimit(Field field) {
        validateMenuField(field);
        if (
            !DataType.CHAR.equals(DataType.toDataType(field.getDataType()))
            || !(field.getFieldLimit() instanceof CharacterFieldLimit limit)
        ) {
            return null;
        }
        return limit;
    }

    private static boolean hasCharacterMenu(CharacterFieldLimit limit) {
        String menuName = limit.getCharMenu();
        return menuName != null && !menuName.isBlank();
    }

    private static void validateMenuField(Field field) {
        if (field == null) {
            throw new IllegalStateException("ARAPI returned no field");
        }
        String name = field.getName();
        if (
            name == null
            || name.isBlank()
            || name.length() > MAX_NAME_LENGTH
            || containsControlCharacters(name)
        ) {
            throw new IllegalStateException("ARAPI returned an invalid field");
        }
    }

    private static String characterMenuStyle(CharacterFieldLimit limit) {
        if (limit.getMenuStyle() == Constants.AR_MENU_APPEND) {
            return "append";
        }
        if (limit.getMenuStyle() == Constants.AR_MENU_OVERWRITE) {
            return "overwrite";
        }
        throw new IllegalStateException(
            "ARAPI returned an invalid character menu style"
        );
    }

    private static String characterMenuType(int menuType) {
        if (menuType == Constants.AR_CHAR_MENU_LIST) {
            return "list";
        }
        if (menuType == Constants.AR_CHAR_MENU_QUERY) {
            return "query";
        }
        if (menuType == Constants.AR_CHAR_MENU_FILE) {
            return "file";
        }
        if (menuType == Constants.AR_CHAR_MENU_SQL) {
            return "sql";
        }
        if (menuType == Constants.AR_CHAR_MENU_SS) {
            return "server_side";
        }
        if (menuType == Constants.AR_CHAR_MENU_DATA_DICTIONARY) {
            return "data_dictionary";
        }
        throw new IllegalStateException(
            "ARAPI returned an unsupported character menu type"
        );
    }

    private static void appendExpandedMenuValues(
        List<MenuItem> items,
        List<String> path,
        List<ExpandedMenuValue> output,
        int maximum,
        Set<MenuItem> visited,
        int depth
    ) {
        if (depth > MAX_MENU_DEPTH) {
            throw new IllegalStateException("character menu is too deep");
        }
        for (MenuItem item : items) {
            if (output.size() >= maximum) {
                return;
            }
            if (item == null || !visited.add(item)) {
                throw new IllegalStateException(
                    "ARAPI returned an invalid character menu item"
                );
            }
            String label = normalizedMenuText(item.getLabel());
            if (item.getType() == Constants.AR_MENU_TYPE_MENU) {
                List<MenuItem> children = item.getSubMenu();
                if (children == null) {
                    throw new IllegalStateException(
                        "ARAPI returned an invalid character submenu"
                    );
                }
                List<String> childPath = new ArrayList<>(path);
                childPath.add(label);
                appendExpandedMenuValues(
                    children,
                    List.copyOf(childPath),
                    output,
                    maximum,
                    visited,
                    depth + 1
                );
            } else if (item.getType() == Constants.AR_MENU_TYPE_VALUE) {
                String value = normalizedMenuText(item.getValue());
                output.add(new ExpandedMenuValue(label, value, path));
            } else {
                throw new IllegalStateException(
                    "ARAPI returned an invalid character menu item type"
                );
            }
        }
    }

    private static String normalizedMenuText(String value) {
        if (
            value == null
            || value.isBlank()
            || value.length() > MAX_MENU_VALUE_LENGTH
            || containsControlCharacters(value)
        ) {
            throw new IllegalStateException(
                "ARAPI returned an invalid character menu value"
            );
        }
        return value.strip();
    }

    private static String dataTypeName(int value) {
        DataType datatype = DataType.toDataType(value);
        if (DataType.NULL.equals(datatype)) {
            return "NULL";
        }
        if (DataType.KEYWORD.equals(datatype)) {
            return "KEYWORD";
        }
        if (DataType.INTEGER.equals(datatype)) {
            return "INTEGER";
        }
        if (DataType.REAL.equals(datatype)) {
            return "REAL";
        }
        if (DataType.CHAR.equals(datatype)) {
            return "CHAR";
        }
        if (DataType.DIARY.equals(datatype)) {
            return "DIARY";
        }
        if (DataType.ENUM.equals(datatype)) {
            return "ENUM";
        }
        if (DataType.TIME.equals(datatype)) {
            return "TIME";
        }
        if (DataType.STATUS_HISTORY.equals(datatype)) {
            return "STATUS_HISTORY";
        }
        if (DataType.BITMASK.equals(datatype)) {
            return "BITMASK";
        }
        if (DataType.BYTES.equals(datatype)) {
            return "BYTES";
        }
        if (DataType.DECIMAL.equals(datatype)) {
            return "DECIMAL";
        }
        if (DataType.ATTACHMENT.equals(datatype)) {
            return "ATTACHMENT";
        }
        if (DataType.CURRENCY.equals(datatype)) {
            return "CURRENCY";
        }
        if (DataType.DATE.equals(datatype)) {
            return "DATE";
        }
        if (DataType.TIME_OF_DAY.equals(datatype)) {
            return "TIME_OF_DAY";
        }
        if (DataType.JOIN.equals(datatype)) {
            return "JOIN";
        }
        if (DataType.TRIM.equals(datatype)) {
            return "TRIM";
        }
        if (DataType.CONTROL.equals(datatype)) {
            return "CONTROL";
        }
        if (DataType.TABLE.equals(datatype)) {
            return "TABLE";
        }
        if (DataType.COLUMN.equals(datatype)) {
            return "COLUMN";
        }
        if (DataType.PAGE.equals(datatype)) {
            return "PAGE";
        }
        if (DataType.PAGE_HOLDER.equals(datatype)) {
            return "PAGE_HOLDER";
        }
        if (DataType.ATTACHMENT_POOL.equals(datatype)) {
            return "ATTACHMENT_POOL";
        }
        if (DataType.ULONG.equals(datatype)) {
            return "ULONG";
        }
        if (DataType.COORDS.equals(datatype)) {
            return "COORDS";
        }
        if (DataType.VIEW.equals(datatype)) {
            return "VIEW";
        }
        if (DataType.DISPLAY.equals(datatype)) {
            return "DISPLAY";
        }
        if (DataType.VALUELIST.equals(datatype)) {
            return "VALUELIST";
        }
        return "UNKNOWN_" + value;
    }

    private static String encodeEntries(
        List<Entry> entries,
        FieldSelection selected,
        int offset,
        int limit,
        Long total
    ) {
        StringBuilder output = new StringBuilder();
        output.append("{\"entries\":[");
        for (int index = 0; index < entries.size(); index++) {
            if (index > 0) {
                output.append(',');
            }
            appendEntry(output, entries.get(index), selected);
        }
        output.append("],\"offset\":").append(offset);
        output.append(",\"limit\":").append(limit);
        if (total != null) {
            output.append(",\"total\":").append(total);
        }
        output.append('}');
        return output.toString();
    }

    private static String encodeEntryResult(
        String entryId,
        Entry entry,
        FieldSelection selected
    ) {
        StringBuilder output = new StringBuilder();
        output.append("{\"entry_id\":");
        appendJsonString(output, entryId);
        output.append(",\"entry\":");
        appendEntry(output, entry, selected);
        output.append('}');
        return output.toString();
    }

    /** Exact, bounded snapshots of the fields authorized by a single write plan. */
    static final class WriteValueSnapshot {
        private WriteValueSnapshot() { }

        static String fingerprint(Entry entry, List<Field> fields, int[] ids) {
            StringBuilder canonical = new StringBuilder("helix-write-values-v1;");
            for (int id : Arrays.stream(ids).sorted().toArray()) {
                Field field = fields.stream().filter(f -> f.getFieldID() == id)
                    .findFirst().orElseThrow(IllegalArgumentException::new);
                String scalar = scalar(entry.get(id));
                canonical.append(id).append(':').append(field.getDataType()).append(':')
                    .append(entry.containsKey(id) ? '1' : '0').append(':')
                    .append(scalar.length()).append(':').append(scalar).append(';');
                if (canonical.length() > 131072) throw new IllegalArgumentException("write snapshot too large");
            }
            try {
                return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(canonical.toString().getBytes(StandardCharsets.UTF_8)));
            } catch (NoSuchAlgorithmException error) {
                throw new IllegalStateException("SHA-256 unavailable", error);
            }
        }

        static boolean equivalent(Value expected, Value observed) {
            return scalar(expected).equals(scalar(observed));
        }

        static Object reviewValue(Value value) {
            scalar(value); // Validate before exposing a value for approval.
            Object raw = value == null ? null : value.getValue();
            if (raw instanceof BigDecimal decimal) return decimal.toString();
            if (raw instanceof Timestamp time) return time.getValue();
            if (raw instanceof DateInfo date) return date.getValue();
            if (raw instanceof Time time) return time.getValue();
            return raw;
        }

        private static String scalar(Value value) {
            Object raw = value == null ? null : value.getValue();
            if (raw == null) return "null";
            if (raw instanceof Timestamp time) raw = time.getValue();
            else if (raw instanceof DateInfo date) raw = date.getValue();
            else if (raw instanceof Time time) raw = time.getValue();
            if (raw instanceof String text && text.length() <= 8192) return "string:" + text;
            if (raw instanceof Boolean flag) return "boolean:" + flag;
            if (raw instanceof BigDecimal number) return "number:" + number.stripTrailingZeros().toString();
            if (raw instanceof BigInteger || raw instanceof Byte || raw instanceof Short
                || raw instanceof Integer || raw instanceof Long)
                return "number:" + new BigDecimal(raw.toString()).stripTrailingZeros().toString();
            if (raw instanceof Double number && Double.isFinite(number))
                return "number:" + BigDecimal.valueOf(number).stripTrailingZeros().toString();
            if (raw instanceof Float number && Float.isFinite(number))
                return "number:" + new BigDecimal(number.toString()).stripTrailingZeros().toString();
            throw new IllegalArgumentException("write value cannot be compared safely");
        }
    }

    private static String encodePreparedEntry(
        String entryId,
        Entry entry,
        FieldSelection selected,
        long precondition,
        String fingerprint, boolean clear
    ) {
        StringBuilder output = new StringBuilder();
        output.append("{\"entry_id\":");
        appendJsonString(output, entryId);
        output.append(",\"entry\":");
        output.append("{\"values\":{");
        for (int i = 0; i < selected.names.size(); i++) {
            if (i > 0) output.append(',');
            appendJsonString(output, selected.names.get(i));
            output.append(':');
            appendJsonValue(output, WriteValueSnapshot.reviewValue(entry.get(selected.ids[i])));
        }
        output.append("}}");
        output.append(",\"precondition\":");
        appendJsonString(output, Long.toString(precondition));
        output.append(",\"values_fingerprint\":");
        appendJsonString(output, fingerprint);
        if (clear) output.append(",\"clear\":true");
        output.append('}');
        return output.toString();
    }

    private static String encodeWriteResult(String entryId)
        throws BadRequest {
        String validated = validateText(entryId, MAX_NAME_LENGTH);
        StringBuilder output = new StringBuilder();
        output.append("{\"entry_id\":");
        appendJsonString(output, validated);
        output.append('}');
        return output.toString();
    }

    private static String encodeCreateResult(String entryId, boolean diagnoseId) {
        String stripped = entryId == null ? null : entryId.strip();
        String category;
        if (stripped == null) {
            category = "absent";
        } else if (stripped.isEmpty()) {
            category = "blank";
        } else if (stripped.length() > MAX_NAME_LENGTH) {
            category = "too_long";
        } else if (containsControlCharacters(stripped)) {
            category = "control_character";
        } else {
            category = "accepted";
        }
        StringBuilder output = new StringBuilder("{\"entry_id\":");
        if ("accepted".equals(category)) {
            appendJsonString(output, stripped);
        } else {
            output.append("null");
        }
        if (diagnoseId) {
            output.append(",\"native_id_category\":");
            appendJsonString(output, category);
        }
        output.append('}');
        return output.toString();
    }

    private static void appendEntry(
        StringBuilder output,
        Entry entry,
        FieldSelection selected
    ) {
        output.append("{\"values\":{");
        for (int index = 0; index < selected.names.size(); index++) {
            if (index > 0) {
                output.append(',');
            }
            appendJsonString(output, selected.names.get(index));
            output.append(':');
            Value value = entry.get(selected.ids[index]);
            appendJsonValue(output, value == null ? null : value.getValue());
        }
        output.append("}}");
    }

    private static void appendJsonValue(
        StringBuilder output,
        Object value
    ) {
        if (value == null) {
            output.append("null");
        } else if (value instanceof Boolean) {
            output.append(value);
        } else if (
            value instanceof Byte
            || value instanceof Short
            || value instanceof Integer
            || value instanceof Long
            || value instanceof BigInteger
            || value instanceof BigDecimal
        ) {
            output.append(value);
        } else if (value instanceof Float number) {
            if (Float.isFinite(number)) {
                output.append(number);
            } else {
                appendJsonString(output, number.toString());
            }
        } else if (value instanceof Double number) {
            if (Double.isFinite(number)) {
                output.append(number);
            } else {
                appendJsonString(output, number.toString());
            }
        } else {
            appendJsonString(output, String.valueOf(value));
        }
    }

    private static void appendJsonString(StringBuilder output, String value) {
        output.append('"');
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            switch (character) {
                case '"' -> output.append("\\\"");
                case '\\' -> output.append("\\\\");
                case '\b' -> output.append("\\b");
                case '\f' -> output.append("\\f");
                case '\n' -> output.append("\\n");
                case '\r' -> output.append("\\r");
                case '\t' -> output.append("\\t");
                default -> {
                    if (character < 0x20) {
                        output.append(
                            String.format("\\u%04x", (int) character)
                        );
                    } else {
                        output.append(character);
                    }
                }
            }
        }
        output.append('"');
    }

    private static void respond(
        HttpExchange exchange,
        int status,
        String payload
    ) throws IOException {
        byte[] body = payload.getBytes(StandardCharsets.UTF_8);
        if (body.length > MAX_RESPONSE_BYTES) {
            status = 502;
            body = (
                "{\"error\":\"bridge response exceeds the safety limit\"}"
            ).getBytes(StandardCharsets.UTF_8);
        }
        exchange.getResponseHeaders().set(
            "Content-Type",
            "application/json; charset=utf-8"
        );
        exchange.getResponseHeaders().set("Cache-Control", "no-store");
        exchange.sendResponseHeaders(status, body.length);
        try (var stream = exchange.getResponseBody()) {
            stream.write(body);
        }
    }

    private static boolean authorizedBridgeRequest(HttpExchange exchange) {
        if (BRIDGE_TOKEN == null || BRIDGE_TOKEN.isBlank()) {
            return true;
        }
        String supplied = exchange.getRequestHeaders().getFirst(
            "X-Helix-Bridge-Token"
        );
        return supplied != null && MessageDigest.isEqual(
            supplied.getBytes(StandardCharsets.UTF_8),
            BRIDGE_TOKEN.getBytes(StandardCharsets.UTF_8)
        );
    }

    private static String bridgeProof(String challenge) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(
                BRIDGE_TOKEN.getBytes(StandardCharsets.UTF_8),
                "HmacSHA256"
            ));
            return Base64.getUrlEncoder().withoutPadding().encodeToString(
                mac.doFinal(challenge.getBytes(StandardCharsets.US_ASCII))
            );
        } catch (GeneralSecurityException error) {
            throw new IllegalStateException("bridge authentication failed");
        }
    }

    @FunctionalInterface
    private interface UserOperation<T> {
        T execute(ARServerUser user)
            throws ARException, BadRequest, AdminRequired;
    }

    private static final class FieldSelection {
        private final List<String> names;
        private final int[] ids;

        FieldSelection(List<String> names, int[] ids) {
            this.names = names;
            this.ids = ids;
        }
    }

    private static final class ExpandedMenuValue {
        private final String label;
        private final String value;
        private final List<String> path;

        ExpandedMenuValue(String label, String value, List<String> path) {
            this.label = label;
            this.value = value;
            this.path = List.copyOf(path);
        }
    }

    private static class BadRequest extends Exception {
        private static final long serialVersionUID = 1L;
    }

    private static final class AmbiguousField extends BadRequest {
        private static final long serialVersionUID = 1L;
    }

    private static final class AdminRequired extends Exception {
        private static final long serialVersionUID = 1L;
    }

    private static final class Conflict extends RuntimeException {
        private static final long serialVersionUID = 1L;
    }
}
