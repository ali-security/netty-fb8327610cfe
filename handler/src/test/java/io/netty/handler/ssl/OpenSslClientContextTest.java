/*
 * Copyright 2016 The Netty Project
 *
 * The Netty Project licenses this file to you under the Apache License,
 * version 2.0 (the "License"); you may not use this file except in compliance
 * with the License. You may obtain a copy of the License at:
 *
 *   https://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
 * WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
 * License for the specific language governing permissions and limitations
 * under the License.
 */
package io.netty.handler.ssl;

import io.netty.handler.ssl.util.InsecureTrustManagerFactory;
import io.netty.util.ReferenceCountUtil;
import io.netty.util.internal.EmptyArrays;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import javax.net.ssl.SSLException;
import javax.net.ssl.X509TrustManager;
import java.io.File;
import java.security.cert.X509Certificate;

import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

public class OpenSslClientContextTest extends SslContextTest  {

    @BeforeAll
    public static void checkOpenSsl() {
        OpenSsl.ensureAvailability();
    }

    @Override
    protected SslContext newSslContext(File crtFile, File keyFile, String pass) throws SSLException {
        return new OpenSslClientContext(crtFile, InsecureTrustManagerFactory.INSTANCE, crtFile, keyFile, pass,
                null, null, IdentityCipherSuiteFilter.INSTANCE, ApplicationProtocolConfig.DISABLED, 0, 0);
    }

    @Test
    public void testEndpointIdentificationIsNeverSkippedForNonExtendedTrustManager() throws Exception {
        // A plain X509TrustManager can not do endpoint identification on its own.
        final X509TrustManager trustAll = new X509TrustManager() {
            @Override
            public void checkClientTrusted(X509Certificate[] chain, String authType) {
                // NOOP
            }

            @Override
            public void checkServerTrusted(X509Certificate[] chain, String authType) {
                // NOOP
            }

            @Override
            public X509Certificate[] getAcceptedIssuers() {
                return EmptyArrays.EMPTY_X509_CERTIFICATES;
            }
        };
        final SslContextBuilder builder = SslContextBuilder.forClient()
                .sslProvider(SslProvider.OPENSSL)
                .trustManager(trustAll)
                .endpointIdentificationAlgorithm("HTTPS");

        if (OpenSslX509TrustManagerWrapper.isWrappingSupported()) {
            // The manager is wrapped into an X509ExtendedTrustManager which performs the endpoint identification.
            assertTrue(ReferenceCountedOpenSslContext.useExtendedTrustManager(
                    OpenSslX509TrustManagerWrapper.wrapIfNeeded(trustAll)));
            ReferenceCountUtil.release(builder.build());
        } else {
            // Without wrapping the configured endpoint identification can not be performed, so building the context
            // must fail instead of silently skipping the hostname verification.
            SSLException e = assertThrows(SSLException.class, builder::build);
            assertInstanceOf(UnsupportedOperationException.class, e.getCause());
        }
    }
}
