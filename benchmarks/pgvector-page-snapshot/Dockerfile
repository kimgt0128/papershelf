FROM papershelf/pgvector-page-snapshot:0.8.7-toolchain AS build
COPY source/ /build/
WORKDIR /build
RUN make -j4 OPTFLAGS="" && make install DESTDIR=/stage
FROM pgvector/pgvector@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8
ARG VARIANT
LABEL io.papershelf.pgvector.commit=f37c13f68b57d2c3472b2214fbcff699d6d34876 io.papershelf.pgvector.variant=$VARIANT
COPY --from=build /stage/ /
