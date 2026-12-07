"use strict";

const swaggerSettings = {{ settings|safe }};

// Only redact the displayed request. Swagger still sends the operator's header.
const redactAuthorization = () => ({
  wrapComponents: {
    curl: (Original, system) => (props) => {
      const headers = props.request?.get("headers");
      const request = headers
        ? props.request.set("headers", headers.filter((_, name) => name.toLowerCase() !== "authorization"))
        : props.request;
      return system.React.createElement(Original, { ...props, request });
    },
  },
});

SwaggerUIBundle({
  ...swaggerSettings,
  url: "{{ schema_url|escapejs }}",
  dom_id: "#swagger-ui",
  presets: [SwaggerUIBundle.presets.apis],
  plugins: [redactAuthorization],
  layout: "BaseLayout",
});
