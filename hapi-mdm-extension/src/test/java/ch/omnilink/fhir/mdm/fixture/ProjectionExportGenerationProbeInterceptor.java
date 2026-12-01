package ch.omnilink.fhir.mdm.fixture;

import ca.uhn.fhir.interceptor.api.Hook;
import ca.uhn.fhir.interceptor.api.IInterceptorService;
import ca.uhn.fhir.interceptor.api.Interceptor;
import ca.uhn.fhir.interceptor.api.Pointcut;
import ca.uhn.fhir.rest.api.server.RequestDetails;
import ca.uhn.fhir.rest.api.server.bulk.BulkExportJobParameters;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.sql.DataSource;
import org.hl7.fhir.instance.model.api.IBaseResource;
import org.springframework.beans.factory.SmartInitializingSingleton;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;

@Component
@Interceptor
@Order(Ordered.LOWEST_PRECEDENCE)
public final class ProjectionExportGenerationProbeInterceptor implements SmartInitializingSingleton {
    private static final String HOLD_HEADER = "X-Omni-Test-Hold-Export-Generation";
    private static final String HOLD_USER_DATA = "omni-test.hold-export-generation";
    private static final int LOCK_CLASS_ID = 1330462281;
    private static final int LOCK_OBJECT_ID = 1162753099;

    private final DataSource dataSource;
    private final IInterceptorService interceptorService;
    private final AtomicBoolean probeClaimed = new AtomicBoolean();

    public ProjectionExportGenerationProbeInterceptor(
            DataSource dataSource, IInterceptorService interceptorService) {
        this.dataSource = Objects.requireNonNull(dataSource);
        this.interceptorService = Objects.requireNonNull(interceptorService);
    }

    @Override
    public void afterSingletonsInstantiated() {
        if (!interceptorService.registerInterceptor(this)) {
            throw new IllegalStateException("Cannot register the export-generation test probe");
        }
    }

    @Hook(Pointcut.STORAGE_INITIATE_BULK_EXPORT)
    public void markExportForPause(BulkExportJobParameters parameters, RequestDetails requestDetails) {
        if (requestDetails != null && "true".equals(requestDetails.getHeader(HOLD_HEADER))) {
            parameters.setUserData(HOLD_USER_DATA, "true");
        }
    }

    @Hook(Pointcut.STORAGE_BULK_EXPORT_RESOURCE_INCLUSION)
    public boolean pauseExportForGenerationProbe(BulkExportJobParameters parameters, IBaseResource resource) {
        if (!"true".equals(parameters.getUserData().get(HOLD_USER_DATA))
                || !probeClaimed.compareAndSet(false, true)) {
            return true;
        }
        try (Connection connection = dataSource.getConnection()) {
            connection.setAutoCommit(false);
            try (Statement statement = connection.createStatement()) {
                statement.execute("SET LOCAL application_name = 'omni-export-generation-probe'");
                try (var rows = statement.executeQuery(
                        "SELECT pg_advisory_xact_lock(" + LOCK_CLASS_ID + ", " + LOCK_OBJECT_ID + ")")) {
                    if (!rows.next()) {
                        throw new SQLException("Export-generation probe lock returned no row");
                    }
                }
            }
            connection.commit();
            return true;
        } catch (SQLException failure) {
            throw new IllegalStateException("Export-generation test probe failed", failure);
        }
    }
}
